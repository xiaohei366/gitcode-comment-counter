import unittest

import gitcode_comment_counter as app


class FakeClient:
    def __init__(self) -> None:
        self.paged_calls = []
        self.get_calls = []

    def paged(self, path, params=None):
        self.paged_calls.append((path, params))
        if path.endswith("/commits"):
            return iter(
                [
                    {
                        "sha": "abc123",
                        "author": {"login": "alice"},
                        "commit": {"author": {"date": "2026-05-25"}, "message": "initial commit"},
                    }
                ]
            )
        return iter([])

    def get(self, path, params=None):
        self.get_calls.append((path, params))
        if path.endswith("/commits/abc123"):
            return {
                "sha": "abc123",
                "commit": {"author": {"date": "2026-05-25"}, "message": "initial commit"},
                "stats": {"additions": 12, "deletions": 3, "total": 15},
                "html_url": "https://gitcode.com/example/repo/commit/abc123",
            }
        return None


class BranchClient:
    def paged(self, path, params=None):
        return iter(
            [
                {"name": "main"},
                {"name": "dev"},
                {"name": ""},
                {"ref": "ignored"},
            ]
        )


class GitCodeCounterTests(unittest.TestCase):
    def test_count_code_contribution_requests_selected_branch(self) -> None:
        client = FakeClient()
        repo = app.RepoRef("example", "repo")

        result = app.count_code_contribution(client, repo, {"alice"}, branch="dev")

        self.assertEqual(result["commits"], 1)
        self.assertEqual(
            client.paged_calls[0],
            ("/repos/example/repo/commits", {"sha": "dev"}),
        )

    def test_count_code_contribution_reports_progress(self) -> None:
        client = FakeClient()
        repo = app.RepoRef("example", "repo")
        messages = []

        app.count_code_contribution(client, repo, {"alice"}, branch="main", progress=messages.append)

        self.assertIn("正在拉取分支 main 的提交列表...", messages)
        self.assertIn("正在读取提交 abc123 的代码量...", messages)

    def test_fetch_repository_branches_returns_branch_names(self) -> None:
        branches = app.fetch_repository_branches(BranchClient(), app.RepoRef("example", "repo"))

        self.assertEqual(branches, ["main", "dev"])


if __name__ == "__main__":
    unittest.main()
