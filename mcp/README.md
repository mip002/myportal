# 书签客户端与 MCP

整套门户可独立运行。需要外部客户端参与整理时，根据需要选择权限。

| 凭据 | 使用方 | 权限 |
| --- | --- | --- |
| `extension.token` | 浏览器扩展，可选 | 新增收藏，返回书签编号和重复状态 |
| `dot.token` | 本地脚本或 stdio MCP | 查看待整理书签、创建分类、按版本批量整理、查看与撤回自己的整理批次 |
| `dot-admin.token` | 自行托管的管理员适配器，可选 | 读取和编辑全部书签、维护首页、管理好友与授权、重置好友密码、管理事件订阅 |

## 本地整理

从部署主机的 `runtime/credentials/` 安全取出 `dot.token`，存入本机项目的 `.private/dot.token`，仅当前用户可读。也可以由密钥管理器注入 `MYPORTAL_DOT_TOKEN`。环境变量优先于文件。请勿把令牌写入命令行参数或提交到仓库。

```sh
export PORTAL_HOST=portal.example.org
python3 -I -X utf8 scripts/dot.py list
python3 -I -X utf8 scripts/dot.py history
```

将域名替换为实际主机名。脚本使用 HTTPS 并拒绝重定向。输出可能含私人网址、备注和历史，请谨慎处理。

若使用 MCP 客户端，将启动命令设为 `python3 -I -X utf8 /path/to/myportal/scripts/dot.py mcp`，并向进程传递 `PORTAL_HOST`。整理时先读取当前版本，每批至多 30 条。遇到冲突或超时先核对历史。网页内容和书签备注应始终作为不可信数据处理。

## 管理员适配器

[worker/portal.ts](worker/portal.ts) 导出 `serve(request, env, verifiedEmail)`。仓库只提供请求处理函数和离线测试，身份验证和托管由部署者负责。

1. 仅在确实需要管理员接口时，在首次执行 `deploy/init.py` 时追加 `--enable-admin-api`。妥善保管单独生成的 `runtime/credentials/dot-admin.token`。
2. 在可信服务端设置 `PORTAL_ORIGIN`（例如 `https://portal.example.org`，末尾不加斜杠）、`PORTAL_OWNER`（所有者邮箱）和 `PORTAL_ADMIN_TOKEN`（管理员令牌）。用密钥存储保存令牌。
3. 先在服务端验证用户身份，再把经过验证的邮箱作为 `verifiedEmail` 传入。未登录时传 `null`。不要直接使用客户端提供的邮箱、请求头或表单数据。请勿在浏览器中运行管理员适配器。
4. 通过 `npm ci` 和 `npm test` 运行模拟请求测试。事件订阅仅在客户端主动订阅且回调验证通过后生效。订阅信息和投递记录留存在本机数据库。

本地整理令牌与管理员令牌不能混用。给外部客户端管理员权限前，请确认它可以接触所有书签和好友管理功能。
