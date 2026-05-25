#!/usr/bin/env python3
"""Count the authenticated GitCode user's comments and code contribution in a repository."""

from __future__ import annotations

import argparse
import getpass
import json
import os
import queue
import re
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Callable, Iterable


DEFAULT_BASE_URL = "https://api.gitcode.com"
DEFAULT_PER_PAGE = 100
DEFAULT_RETRIES = 4
TOKEN_HELP_URL = "https://gitcode.com/setting/token-classic"
ProgressCallback = Callable[[str], None]


class GitCodeError(RuntimeError):
    """Raised when the GitCode API cannot be queried or parsed."""


@dataclass(frozen=True)
class RepoRef:
    owner: str
    repo: str

    @property
    def full_name(self) -> str:
        return f"{self.owner}/{self.repo}"


class GitCodeClient:
    def __init__(
        self,
        token: str,
        base_url: str = DEFAULT_BASE_URL,
        timeout: int = 45,
        retries: int = DEFAULT_RETRIES,
    ) -> None:
        self.token = token
        self.base_url = base_url.rstrip("/")
        self.timeout = timeout
        self.retries = retries

    def get(self, path: str, params: dict[str, Any] | None = None) -> Any:
        url = f"{self.base_url}/api/v5{path}"
        if params:
            url += "?" + urllib.parse.urlencode(params)

        last_error: Exception | None = None
        for attempt in range(self.retries):
            try:
                request = urllib.request.Request(
                    url,
                    headers={
                        "Authorization": f"Bearer {self.token}",
                        "Accept": "application/json",
                        "User-Agent": "gitcode-comment-counter/1.0",
                    },
                )
                with urllib.request.urlopen(request, timeout=self.timeout) as response:
                    body = response.read().decode("utf-8")
                    return json.loads(body) if body else None
            except urllib.error.HTTPError as exc:
                body = exc.read().decode("utf-8", errors="replace")[:800]
                if exc.code in {429, 500, 502, 503, 504} and attempt + 1 < self.retries:
                    last_error = GitCodeError(f"HTTP {exc.code}: {body}")
                    time.sleep(1.5 * (attempt + 1))
                    continue
                raise GitCodeError(f"GitCode API returned HTTP {exc.code} for {path}: {body}") from exc
            except (urllib.error.URLError, TimeoutError, OSError) as exc:
                last_error = exc
                if attempt + 1 < self.retries:
                    time.sleep(1.5 * (attempt + 1))
                    continue
                break

        raise GitCodeError(f"GitCode API request failed for {path}: {last_error}")

    def paged(self, path: str, params: dict[str, Any] | None = None) -> Iterable[dict[str, Any]]:
        page = 1
        while True:
            page_params = {"page": page, "per_page": DEFAULT_PER_PAGE}
            if params:
                page_params.update(params)

            payload = self.get(path, page_params)
            items = extract_list(payload)
            if not items:
                return

            for item in items:
                if isinstance(item, dict):
                    yield item

            if len(items) < DEFAULT_PER_PAGE:
                return

            page += 1


def parse_repo(value: str) -> RepoRef:
    text = value.strip()
    if not text:
        raise ValueError("repository address is empty")

    if text.startswith("git@"):
        match = re.search(r"gitcode\.com[:/](?P<owner>[^/]+)/(?P<repo>[^/.]+)(?:\.git)?$", text)
        if not match:
            raise ValueError(f"cannot parse GitCode repository address: {value}")
        return RepoRef(match.group("owner"), strip_repo_suffix(match.group("repo")))

    parsed = urllib.parse.urlparse(text)
    if parsed.scheme and parsed.netloc:
        parts = [part for part in parsed.path.strip("/").split("/") if part]
        if len(parts) < 2:
            raise ValueError(f"repository URL must contain owner and repo: {value}")
        return RepoRef(parts[0], strip_repo_suffix(parts[1]))

    parts = [part for part in text.strip("/").split("/") if part]
    if len(parts) == 2:
        return RepoRef(parts[0], strip_repo_suffix(parts[1]))

    raise ValueError(f"cannot parse GitCode repository address: {value}")


def strip_repo_suffix(repo: str) -> str:
    return repo[:-4] if repo.endswith(".git") else repo


def extract_list(payload: Any) -> list[Any]:
    if payload is None:
        return []
    if isinstance(payload, list):
        return payload
    if isinstance(payload, dict):
        for key in ("comments", "data", "list", "items", "pulls", "issues"):
            value = payload.get(key)
            if isinstance(value, list):
                return value
    raise GitCodeError(f"unexpected paged response shape: {describe_payload(payload)}")


def describe_payload(payload: Any) -> str:
    if isinstance(payload, dict):
        return f"dict keys={list(payload.keys())[:12]}"
    return type(payload).__name__


def identity_keys(user: dict[str, Any]) -> set[str]:
    keys: set[str] = set()
    for key in ("id", "login", "username", "name"):
        value = user.get(key)
        if value not in (None, ""):
            keys.add(str(value))
    return keys


def comment_author_keys(comment: dict[str, Any]) -> set[str]:
    user = comment.get("user") or comment.get("author") or comment.get("creator") or {}
    return identity_keys(user) if isinstance(user, dict) else set()


def is_comment_from_user(comment: dict[str, Any], my_keys: set[str]) -> bool:
    return bool(comment_author_keys(comment) & my_keys)


def commit_author_keys(commit: dict[str, Any]) -> set[str]:
    keys: set[str] = set()
    for user in (
        commit.get("author"),
        commit.get("committer"),
        (commit.get("commit") or {}).get("author"),
        (commit.get("commit") or {}).get("committer"),
    ):
        if isinstance(user, dict):
            keys |= identity_keys(user)
            email = user.get("email")
            if email:
                keys.add(str(email))
    return keys


def count_repository_stats(
    client: GitCodeClient,
    repo: RepoRef,
    include_issues: bool,
    include_code_stats: bool,
    branch: str = "main",
    progress: ProgressCallback | None = None,
) -> dict[str, Any]:
    emit_progress(progress, "正在读取当前 token 用户信息...")
    me = client.get("/user")
    if not isinstance(me, dict):
        raise GitCodeError(f"unexpected /user response shape: {describe_payload(me)}")

    my_keys = identity_keys(me)
    if not my_keys:
        raise GitCodeError("authenticated user response did not contain id/login/name fields")

    issue_comments: list[dict[str, Any]] = []
    if include_issues:
        emit_progress(progress, "正在拉取仓库 Issue 评论...")
        issue_comments = list(client.paged(f"/repos/{repo.owner}/{repo.repo}/issues/comments"))

    my_issue_comments = [comment for comment in issue_comments if is_comment_from_user(comment, my_keys)]

    emit_progress(progress, "正在拉取仓库 PR 列表...")
    pulls = list(client.paged(f"/repos/{repo.owner}/{repo.repo}/pulls", {"state": "all"}))
    total_pr_comments = 0
    my_pr_comments = 0
    pr_breakdown: list[dict[str, Any]] = []
    errors: list[dict[str, str]] = []

    for pull in pulls:
        number = pull.get("number") or pull.get("iid") or pull.get("id")
        if number is None:
            continue

        try:
            emit_progress(progress, f"正在拉取 PR #{number} 评论...")
            comments = list(client.paged(f"/repos/{repo.owner}/{repo.repo}/pulls/{number}/comments"))
        except GitCodeError as exc:
            errors.append({"number": str(number), "error": str(exc)})
            continue

        total_pr_comments += len(comments)
        mine = [comment for comment in comments if is_comment_from_user(comment, my_keys)]
        if mine:
            my_pr_comments += len(mine)
            pr_breakdown.append(
                {
                    "number": number,
                    "title": pull.get("title") or "",
                    "state": pull.get("state") or "",
                    "my_comments": len(mine),
                    "url": pull.get("html_url") or pull.get("url") or "",
                }
            )

    return {
        "generated_at": datetime.now().astimezone().isoformat(timespec="seconds"),
        "repo": repo.full_name,
        "branch": branch,
        "user": {key: me.get(key) for key in ("id", "login", "username", "name") if key in me},
        "pull_requests_seen": len(pulls),
        "issue_comments_total_in_repo": len(issue_comments),
        "my_issue_comments": len(my_issue_comments),
        "pr_comments_total_in_repo": total_pr_comments,
        "my_pr_comments": my_pr_comments,
        "my_comments_combined": len(my_issue_comments) + my_pr_comments,
        "pr_breakdown": sorted(pr_breakdown, key=lambda item: numeric_sort_key(item.get("number"))),
        "code_contribution": (
            count_code_contribution(client, repo, my_keys, branch=branch, progress=progress)
            if include_code_stats
            else empty_code_contribution()
        ),
        "errors": errors,
    }


def emit_progress(progress: ProgressCallback | None, message: str) -> None:
    if progress:
        progress(message)


def empty_code_contribution() -> dict[str, Any]:
    return {
        "commits": 0,
        "additions": 0,
        "deletions": 0,
        "total_changed": 0,
        "net_lines": 0,
        "commit_breakdown": [],
    }


def count_code_contribution(
    client: GitCodeClient,
    repo: RepoRef,
    my_keys: set[str],
    branch: str = "main",
    progress: ProgressCallback | None = None,
) -> dict[str, Any]:
    branch_name = branch.strip() or "main"
    emit_progress(progress, f"正在拉取分支 {branch_name} 的提交列表...")
    matched_commits = [
        commit
        for commit in client.paged(f"/repos/{repo.owner}/{repo.repo}/commits", {"sha": branch_name})
        if commit_author_keys(commit) & my_keys
    ]

    additions = 0
    deletions = 0
    total_changed = 0
    commit_breakdown: list[dict[str, Any]] = []

    for commit in matched_commits:
        sha = commit.get("sha")
        if not sha:
            continue

        emit_progress(progress, f"正在读取提交 {str(sha)[:8]} 的代码量...")
        detail = client.get(f"/repos/{repo.owner}/{repo.repo}/commits/{sha}")
        if not isinstance(detail, dict):
            continue

        stats = detail.get("stats") if isinstance(detail.get("stats"), dict) else {}
        add = safe_int(stats.get("additions"))
        delete = safe_int(stats.get("deletions"))
        total = safe_int(stats.get("total"), add + delete)
        additions += add
        deletions += delete
        total_changed += total

        commit_data = detail.get("commit") or commit.get("commit") or {}
        author = commit_data.get("author") if isinstance(commit_data.get("author"), dict) else {}
        commit_breakdown.append(
            {
                "sha": sha,
                "short_sha": str(sha)[:8],
                "message": first_line(commit_data.get("message") or ""),
                "date": author.get("date") or "",
                "additions": add,
                "deletions": delete,
                "total_changed": total,
                "url": detail.get("html_url") or commit.get("html_url") or "",
            }
        )

    return {
        "commits": len(matched_commits),
        "additions": additions,
        "deletions": deletions,
        "total_changed": total_changed,
        "net_lines": additions - deletions,
        "commit_breakdown": sorted(commit_breakdown, key=lambda item: str(item.get("date", "")), reverse=True),
    }


def fetch_repository_branches(client: GitCodeClient, repo: RepoRef) -> list[str]:
    branches: list[str] = []
    for branch in client.paged(f"/repos/{repo.owner}/{repo.repo}/branches"):
        name = branch.get("name") if isinstance(branch, dict) else None
        if isinstance(name, str) and name.strip():
            branches.append(name.strip())
    return branches


def safe_int(value: Any, default: int = 0) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def first_line(value: str) -> str:
    return value.splitlines()[0] if value else ""


def numeric_sort_key(value: Any) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return 0


def format_markdown(result: dict[str, Any]) -> str:
    user = result.get("user") or {}
    login = user.get("login") or user.get("username") or user.get("name") or user.get("id") or "unknown"
    lines = [
        f"# GitCode Repository Activity",
        "",
        f"- Repository: `{result['repo']}`",
        f"- Code stats branch: `{result.get('branch') or 'main'}`",
        f"- User: `{login}`",
        f"- Generated at: `{result['generated_at']}`",
        f"- Pull requests scanned: `{result['pull_requests_seen']}`",
        f"- Issue comments by user: `{result['my_issue_comments']}`",
        f"- PR comments by user: `{result['my_pr_comments']}`",
        f"- Combined comments by user: `{result['my_comments_combined']}`",
        f"- Total PR comments in repository: `{result['pr_comments_total_in_repo']}`",
        f"- Total issue comments in repository: `{result['issue_comments_total_in_repo']}`",
        "",
        "## Code Contribution",
        "",
    ]

    code = result.get("code_contribution") or empty_code_contribution()
    lines.extend(
        [
            f"- Commits by user: `{code.get('commits', 0)}`",
            f"- Added lines: `{code.get('additions', 0)}`",
            f"- Deleted lines: `{code.get('deletions', 0)}`",
            f"- Total changed lines: `{code.get('total_changed', 0)}`",
            f"- Net lines: `{code.get('net_lines', 0)}`",
            "",
            "## Commit Breakdown",
            "",
        ]
    )

    commits = code.get("commit_breakdown") or []
    if commits:
        lines.extend(["| Commit | Message | Date | + | - | Total | URL |", "|---|---|---|---:|---:|---:|---|"])
        for item in commits:
            lines.append(
                "| {sha} | {message} | {date} | {additions} | {deletions} | {total} | {url} |".format(
                    sha=escape_md(str(item.get("short_sha", ""))),
                    message=escape_md(str(item.get("message", ""))),
                    date=escape_md(str(item.get("date", ""))),
                    additions=item.get("additions", 0),
                    deletions=item.get("deletions", 0),
                    total=item.get("total_changed", 0),
                    url=escape_md(str(item.get("url", ""))),
                )
            )
    else:
        lines.append("No commits by this user were found in the repository commit history.")

    lines.extend(
        [
            "",
        "## PR Breakdown",
        "",
        ]
    )

    breakdown = result.get("pr_breakdown") or []
    if breakdown:
        lines.extend(["| PR | Title | State | My comments | URL |", "|---:|---|---|---:|---|"])
        for item in breakdown:
            lines.append(
                "| {number} | {title} | {state} | {my_comments} | {url} |".format(
                    number=escape_md(str(item.get("number", ""))),
                    title=escape_md(str(item.get("title", ""))),
                    state=escape_md(str(item.get("state", ""))),
                    my_comments=item.get("my_comments", 0),
                    url=escape_md(str(item.get("url", ""))),
                )
            )
    else:
        lines.append("No PR comments by this user were found.")

    errors = result.get("errors") or []
    if errors:
        lines.extend(["", "## API Errors", ""])
        for item in errors:
            lines.append(f"- PR `{item.get('number')}`: {item.get('error')}")

    return "\n".join(lines) + "\n"


def escape_md(value: str) -> str:
    return value.replace("|", "\\|").replace("\n", " ")


def resolve_token(args: argparse.Namespace) -> str:
    if args.token:
        return args.token
    if args.token_file:
        with open(args.token_file, "r", encoding="utf-8") as handle:
            token = handle.read().strip()
            if token:
                return token
    env_token = os.environ.get(args.token_env)
    if env_token:
        return env_token
    if args.prompt_token:
        token = getpass.getpass("GitCode access token: ").strip()
        if token:
            return token
    raise GitCodeError(
        f"missing token: pass --token, --token-file, set {args.token_env}, or use --prompt-token"
    )


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Count the authenticated GitCode user's comments and code contribution in a repository."
    )
    parser.add_argument("repo_arg", nargs="?", help="GitCode repo URL or owner/repo, e.g. https://gitcode.com/owner/repo")
    parser.add_argument("--repo", dest="repo_opt", help="GitCode repo URL or owner/repo")
    parser.add_argument("--token", help="GitCode personal access token. Prefer --token-file or env var for shared machines.")
    parser.add_argument("--token-file", help="Path to a text file containing the GitCode token.")
    parser.add_argument("--token-env", default="GITCODE_ACCESS_TOKEN", help="Environment variable name for the token.")
    parser.add_argument("--prompt-token", action="store_true", help="Prompt for the token without echoing it.")
    parser.add_argument("--base-url", default=DEFAULT_BASE_URL, help="GitCode API base URL.")
    parser.add_argument("--format", choices=("markdown", "json"), default="markdown", help="Output format.")
    parser.add_argument("--output", help="Write output to this file instead of stdout.")
    parser.add_argument("--no-issues", action="store_true", help="Skip repository issue comment counting.")
    parser.add_argument("--no-code-stats", action="store_true", help="Skip commit additions/deletions counting.")
    parser.add_argument("--branch", default="main", help="Branch used for code contribution counting.")
    parser.add_argument("--gui", action="store_true", help="Open the graphical interface.")
    parser.add_argument("--timeout", type=int, default=45, help="HTTP request timeout in seconds.")
    parser.add_argument("--retries", type=int, default=DEFAULT_RETRIES, help="Retry count for transient API errors.")
    return parser


def main(argv: list[str] | None = None) -> int:
    configure_console_encoding()

    parser = build_parser()
    args = parser.parse_args(argv)

    repo_value = args.repo_opt or args.repo_arg
    if args.gui or not repo_value:
        return run_gui()

    if not repo_value:
        parser.error("repo is required. Pass a positional repo URL or --repo.")

    try:
        repo = parse_repo(repo_value)
        token = resolve_token(args)
        client = GitCodeClient(token, args.base_url, args.timeout, args.retries)
        result = count_repository_stats(
            client,
            repo,
            include_issues=not args.no_issues,
            include_code_stats=not args.no_code_stats,
            branch=args.branch,
        )
        output = (
            json.dumps(result, ensure_ascii=False, indent=2) + "\n"
            if args.format == "json"
            else format_markdown(result)
        )
        if args.output:
            with open(args.output, "w", encoding="utf-8") as handle:
                handle.write(output)
        else:
            sys.stdout.write(output)
        return 0
    except (GitCodeError, ValueError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1


def configure_console_encoding() -> None:
    for stream_name in ("stdout", "stderr"):
        stream = getattr(sys, stream_name, None)
        if hasattr(stream, "reconfigure"):
            try:
                stream.reconfigure(encoding="utf-8")
            except (OSError, ValueError):
                pass


def run_gui() -> int:
    try:
        import tkinter as tk
        from tkinter import messagebox, scrolledtext, ttk
        import webbrowser
    except Exception as exc:
        print(f"error: tkinter GUI is unavailable: {exc}", file=sys.stderr)
        return 1

    root = tk.Tk()
    root.title("GitCode Comment Counter")
    root.geometry("900x720")
    root.minsize(760, 560)

    work_queue: queue.Queue[tuple[str, Any]] = queue.Queue()

    main = tk.Frame(root, padx=16, pady=14)
    main.pack(fill=tk.BOTH, expand=True)

    tk.Label(main, text="GitCode 仓库地址").grid(row=0, column=0, sticky="w")
    repo_var = tk.StringVar(value="https://gitcode.com/openharmony-dotnet/UnrealCSharp")
    repo_entry = tk.Entry(main, textvariable=repo_var)
    repo_entry.grid(row=1, column=0, columnspan=3, sticky="ew", pady=(4, 12))

    tk.Label(main, text="GitCode Token").grid(row=2, column=0, sticky="w")
    token_var = tk.StringVar(value=os.environ.get("GITCODE_ACCESS_TOKEN", ""))
    token_entry = tk.Entry(main, textvariable=token_var, show="*")
    token_entry.grid(row=3, column=0, columnspan=3, sticky="ew", pady=(4, 6))

    hint = tk.Label(
        main,
        text=f"Token 可以从 {TOKEN_HELP_URL} 获取。工具只读取 API，不会保存 token。",
        fg="#0b5cad",
        cursor="hand2",
    )
    hint.grid(row=4, column=0, columnspan=3, sticky="w", pady=(0, 12))
    hint.bind("<Button-1>", lambda _event: webbrowser.open(TOKEN_HELP_URL))

    include_issues_var = tk.BooleanVar(value=True)
    include_code_var = tk.BooleanVar(value=True)
    branch_var = tk.StringVar(value="main")
    branch_loading = {"value": False}
    controls_frame = tk.Frame(main)
    controls_frame.grid(row=5, column=0, columnspan=3, sticky="ew")
    controls_frame.columnconfigure(0, weight=1)
    controls_frame.columnconfigure(1, weight=0)

    branch_frame = tk.Frame(controls_frame)
    branch_frame.grid(row=0, column=0, sticky="w")
    tk.Label(branch_frame, text="代码量统计分支").pack(side=tk.LEFT)
    branch_combo = ttk.Combobox(branch_frame, textvariable=branch_var, values=("main",), width=22)
    branch_combo.pack(side=tk.LEFT, padx=(8, 0))

    options_frame = tk.Frame(controls_frame)
    options_frame.grid(row=0, column=1, sticky="e")
    tk.Checkbutton(options_frame, text="统计 Issue 评论", variable=include_issues_var).pack(side=tk.LEFT)
    tk.Checkbutton(options_frame, text="统计个人提交代码量", variable=include_code_var).pack(side=tk.LEFT, padx=(12, 0))

    status_var = tk.StringVar(value="输入 token 和仓库地址后点击“开始统计”。")
    status = tk.Label(main, textvariable=status_var, anchor="w")
    status.grid(row=6, column=0, columnspan=3, sticky="ew", pady=(10, 6))

    output = scrolledtext.ScrolledText(main, wrap=tk.WORD, height=28)
    output.grid(row=7, column=0, columnspan=3, sticky="nsew")

    button_frame = tk.Frame(main)
    button_frame.grid(row=8, column=0, columnspan=3, sticky="ew", pady=(12, 0))

    start_button = tk.Button(button_frame, text="开始统计")
    start_button.pack(side=tk.LEFT)

    def copy_output() -> None:
        text = output.get("1.0", tk.END).strip()
        if text:
            root.clipboard_clear()
            root.clipboard_append(text)
            status_var.set("结果已复制到剪贴板。")

    tk.Button(button_frame, text="复制结果", command=copy_output).pack(side=tk.LEFT, padx=(8, 0))
    tk.Button(button_frame, text="打开 Token 页面", command=lambda: webbrowser.open(TOKEN_HELP_URL)).pack(
        side=tk.LEFT, padx=(8, 0)
    )

    main.columnconfigure(0, weight=1)
    main.columnconfigure(1, weight=0)
    main.columnconfigure(2, weight=0)
    main.rowconfigure(7, weight=1)

    def set_output(text: str) -> None:
        output.delete("1.0", tk.END)
        output.insert(tk.END, text)

    def append_output(text: str) -> None:
        output.insert(tk.END, text)
        output.see(tk.END)

    def refresh_branches() -> None:
        if branch_loading["value"]:
            return
        repo_text = repo_var.get()
        token = token_var.get().strip()
        try:
            repo = parse_repo(repo_text)
        except ValueError as exc:
            status_var.set(f"仓库地址无效，无法拉取分支：{exc}")
            return
        if not token:
            status_var.set(f"请输入 token 后再拉取分支，获取地址：{TOKEN_HELP_URL}")
            return

        status_var.set("正在拉取仓库分支列表...")
        branch_loading["value"] = True

        def branch_worker() -> None:
            try:
                client = GitCodeClient(token)
                branches = fetch_repository_branches(client, repo)
                work_queue.put(("branches", branches))
            except Exception as exc:
                work_queue.put(("branch_error", str(exc)))

        threading.Thread(target=branch_worker, daemon=True).start()

    branch_combo.bind("<Button-1>", lambda _event: refresh_branches())

    def worker(repo_text: str, token: str, include_issues: bool, include_code: bool, branch: str) -> None:
        try:
            repo = parse_repo(repo_text)
            if not token:
                raise GitCodeError(f"请输入 token，获取地址：{TOKEN_HELP_URL}")
            client = GitCodeClient(token)
            result = count_repository_stats(
                client,
                repo,
                include_issues=include_issues,
                include_code_stats=include_code,
                branch=branch,
                progress=lambda message: work_queue.put(("progress", message)),
            )
            work_queue.put(("ok", format_markdown(result)))
        except Exception as exc:
            work_queue.put(("error", str(exc)))

    def start() -> None:
        start_button.configure(state=tk.DISABLED)
        status_var.set("正在调用 GitCode API，请等待。仓库 PR/commit 较多时可能需要几十秒。")
        set_output("")
        threading.Thread(
            target=worker,
            args=(
                repo_var.get(),
                token_var.get().strip(),
                include_issues_var.get(),
                include_code_var.get(),
                branch_var.get().strip() or "main",
            ),
            daemon=True,
        ).start()

    def poll() -> None:
        try:
            kind, payload = work_queue.get_nowait()
        except queue.Empty:
            root.after(150, poll)
            return

        if kind == "progress":
            append_output(f"{payload}\n")
        elif kind == "branches":
            branch_loading["value"] = False
            branches = payload or ["main"]
            branch_combo.configure(values=branches)
            if branch_var.get().strip() not in branches:
                branch_var.set(branches[0])
            status_var.set(f"已拉取 {len(branches)} 个分支。")
        elif kind == "branch_error":
            branch_loading["value"] = False
            status_var.set("分支拉取失败。")
            append_output(f"branch error: {payload}\n")
        elif kind == "ok":
            start_button.configure(state=tk.NORMAL)
            status_var.set("统计完成。")
            set_output(payload)
        else:
            start_button.configure(state=tk.NORMAL)
            status_var.set("统计失败。")
            append_output(f"error: {payload}\n")
            messagebox.showerror("统计失败", str(payload))
        root.after(150, poll)

    start_button.configure(command=start)
    root.after(150, poll)
    root.mainloop()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
