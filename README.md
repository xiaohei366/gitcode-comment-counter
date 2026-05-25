# GitCode Comment Counter

统计某个 GitCode token 对应用户在指定仓库里的评论数量和提交代码量，并输出：

- 当前 token 对应用户
- 扫描到的 PR 数
- 仓库 Issue 评论总数
- 该用户 Issue 评论数
- 仓库 PR 评论总数
- 该用户 PR 评论数
- 按 PR 展开的个人评论分布
- 该用户提交数
- 该用户提交的增加行、删除行、总变更行、净增行
- 按 commit 展开的个人代码量分布

工具默认调用 GitCode API：

- `GET /api/v5/user`
- `GET /api/v5/repos/:owner/:repo/issues/comments`
- `GET /api/v5/repos/:owner/:repo/pulls?state=all`
- `GET /api/v5/repos/:owner/:repo/pulls/:number/comments`
- `GET /api/v5/repos/:owner/:repo/commits`
- `GET /api/v5/repos/:owner/:repo/commits/:sha`

## 文件说明

- `gitcode_comment_counter.py`: Python 源码版本，无第三方运行依赖。
- `gitcode-comment-counter.exe`: Windows 单文件可执行版本，可在没有 Python 开发环境的机器上运行。
- `build_exe.ps1`: 重新构建 exe 的 PowerShell 脚本，需要本机有 Python 和 PyInstaller。

## 快速使用 exe 图形界面

双击 `gitcode-comment-counter.exe`，或者不带参数运行：

```powershell
.\gitcode-comment-counter.exe
```

界面中填写：

- `GitCode 仓库地址`：例如 `https://gitcode.com/openharmony-dotnet/UnrealCSharp`
- `GitCode Token`：可以从 https://gitcode.com/setting/token-classic 获取
- `代码量统计分支`：默认 `main`，点击下拉框会按当前仓库和 token 拉取可选分支

点击 `开始统计` 后，工具会输出 Markdown 格式结果。界面不会保存 token。

## 命令行使用 exe

推荐把 token 放到环境变量，避免把 token 留在命令历史中：

```powershell
$env:GITCODE_ACCESS_TOKEN="你的 GitCode token"
.\gitcode-comment-counter.exe https://gitcode.com/openharmony-dotnet/UnrealCSharp
```

也可以直接传 token：

```powershell
.\gitcode-comment-counter.exe --token "你的 GitCode token" https://gitcode.com/openharmony-dotnet/UnrealCSharp
```

如果不想让 token 回显：

```powershell
.\gitcode-comment-counter.exe --prompt-token https://gitcode.com/openharmony-dotnet/UnrealCSharp
```

如果只想打开图形界面：

```powershell
.\gitcode-comment-counter.exe --gui
```

## 使用 Python 源码

```powershell
python .\gitcode_comment_counter.py --token "你的 GitCode token" https://gitcode.com/openharmony-dotnet/UnrealCSharp
```

仓库参数支持以下形式：

```text
https://gitcode.com/openharmony-dotnet/UnrealCSharp
openharmony-dotnet/UnrealCSharp
git@gitcode.com:openharmony-dotnet/UnrealCSharp.git
```

## 输出 JSON

默认输出 Markdown。需要机器可读结果时使用：

```powershell
.\gitcode-comment-counter.exe --format json https://gitcode.com/openharmony-dotnet/UnrealCSharp
```

写入文件：

```powershell
.\gitcode-comment-counter.exe --format json --output result.json https://gitcode.com/openharmony-dotnet/UnrealCSharp
```

跳过代码量统计：

```powershell
.\gitcode-comment-counter.exe --no-code-stats https://gitcode.com/openharmony-dotnet/UnrealCSharp
```

指定代码量统计分支：

```powershell
.\gitcode-comment-counter.exe --branch dev https://gitcode.com/openharmony-dotnet/UnrealCSharp
```

## 重新构建 exe

在该目录下执行：

```powershell
.\build_exe.ps1
```

构建成功后会生成或覆盖：

```text
gitcode-comment-counter.exe
```

## 注意事项

- 不要把 token 写进 README、脚本或提交到 GitHub。
- `--token` 会出现在命令历史或进程参数中；共享机器上推荐用环境变量、`--token-file` 或 `--prompt-token`。
- 如果 GitCode API 偶发 SSL 或 5xx 错误，工具会自动重试。
- 默认会统计 Issue 评论和 PR 评论；如果只关心 PR 评论，可以加 `--no-issues`。
- 代码量统计基于 GitCode commit detail 的 `stats.additions`、`stats.deletions`、`stats.total` 字段，并按 token 用户的 `login/name/id` 匹配指定分支上的 commit author/committer。

## License

MIT
