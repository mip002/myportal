# My Portal

自托管的个人书签首页。可以直接在网页里用，也可以把它设为 Chrome 或 Edge 的新标签页。管理员在不同设备上共用同一套书签和首页设置，好友只能访问单独授权的工具。

- **收藏和整理**　从扩展保存当前页或链接，写下备注。新收藏进入「待整理」，可以搜索、分类、锁定字段，或在修改记录里撤回操作。
- **首页和离线浏览**　拖动常用书签排序，切换搜索引擎，上传壁纸。扩展可在本机缓存最近 7 天内同步的首页。
- **工具共享**　创建好友账号，逐项授权和撤销。内置一个访问测试页，方便接入自己的服务前验证权限。
- **自动整理**　可选用本地 MCP 客户端批量整理书签。另提供需要独立身份验证的管理员接口。

## 部署

准备一台 Linux 主机、一个指向它的域名，以及可用的 TCP 80、443 端口。安装 Docker Engine、Docker Compose v2、Python 3.12、venv 和 OpenSSL。默认由仓库里的 Caddy 负责 HTTPS。已有网关占用端口时，请先合并入口配置。

克隆本仓库，在项目根目录运行下列命令。将 `portal.example.org` 换成自己的小写域名，不含协议、端口和路径。

```sh
python3 -m venv .venv
.venv/bin/python -m pip install argon2-cffi==25.1.0
sudo .venv/bin/python deploy/init.py --host portal.example.org
sudo docker compose build access maintenance
sudo docker compose up -d --wait
sudo docker compose ps
```

第一次启动会新建 SQLite 数据库、登录凭据和扩展公钥。数据库只包含「待整理」「我的工具」两个分类和指向本站 `/shared/` 的快捷方式。无需安装 OneNav 或准备旧数据库。

1. 在私密终端用 `sudo cat runtime/credentials/admin.txt` 读取随机密码。访问自己的域名，以 `admin` 登录。请将密码保存到密码管理器。
2. 点首页「+」添加书签，右键图标可编辑或置顶。点左侧「整理」管理分类、查看历史。
3. 点头像下的「安装浏览器扩展」，从 `/extension/` 下载 ZIP。解压到固定目录，打开浏览器扩展管理页，开启开发者模式并加载该目录。详见[扩展说明](extension/README.md)。
4. 点「好友账号」创建一个测试账号。先验证账号无法打开 `/apps/example/`，再授予「访问测试」权限并从 `/shared/` 打开。撤权会作用于后续请求。

## 数据和权限

- `runtime/` 包含数据库、登录配置、令牌校验值和备份。首次生成的明文密码和令牌在仅 root 可读的 `runtime/credentials/`，该目录不会挂载到容器。请单独保管凭据，勿上传运行目录、浏览器配置、扩展包或数据库。
- 只有 Caddy 发布端口。Authelia 验证登录，Caddy 清除外部传入的身份头，再向内部服务转发验证后的身份。请勿把 `access`、`maintenance`、`events` 直接暴露到公网。
- 保存书签时会保留完整网址。抓取服务会请求公开网页和图标，目标网站可看到服务器的请求。请勿收藏带登录票据、私密参数或一次性操作的链接。
- 扩展包绑定当前域名和独立的扩展 ID。通过登录会话即可收藏，可选的 `extension.token` 仅允许新增。离线缓存按浏览器配置保存，共用设备建议直接使用网页版。
- [本地整理客户端和 MCP 接入](mcp/README.md)说明了不同令牌的权限。管理员 API 默认关闭，常规部署无需第三方账号。

## 接入自建工具

在 [access/tools.json](access/tools.json) 为工具填写唯一 ID、名称、描述和 `/apps/<id>/` 路径。参考 [deploy/portal.caddy](deploy/portal.caddy) 中的 `example` 段，先用 `forward_auth access:8080` 检查对应的 `/check/<id>`，再把访问测试的 `respond` 换成内网服务的 `reverse_proxy`。确保页面、API、图标和下载都在同一授权路径下。用 `header_up -Remote-User` 避免向工具传递账号。

同域应用可执行同源脚本，只接入可信工具。修改后重新构建 `access` 并重建 `proxy`。使用无授权账号检查直链，再逐个授权。

## 更新和备份

```sh
sudo python3 deploy/backup.py
# 将源码更新到选定版本，保留 runtime/ 目录
sudo .venv/bin/python deploy/init.py
sudo docker compose build access maintenance
sudo docker compose up -d --wait --force-recreate
```

备份脚本在 `runtime/backups/` 下生成带时间戳的目录，校验两份 SQLite 快照并保存身份配置、令牌校验值和扩展公钥。请把完整备份加密后另存到其他设备。明文凭据和 Caddy 的 TLS 数据卷需另行保管。

再次运行初始化程序会保留现有账号、数据和扩展 ID。若检测到关键文件缺失或域名不同，程序会停止。恢复时先停止本项目容器并另存现状，按同一时间点的备份恢复整组数据，避免混用旧的 SQLite WAL 文件。`data/` 和 `tokens.json` 归 UID 10001，`auth/`、`identities/` 和 `healthcheck.env` 归 UID 10002。恢复后先验证登录和授权。

## 本地开发与测试

请在独立的源码副本中运行。下面的测试使用临时数据库、合成书签和保留域名，无需连接真实门户。浏览器测试和可选的 MCP 测试使用 Node.js 24。

```sh
python3 -m venv .venv
. .venv/bin/activate
python -m pip install -r requirements-dev.txt
python deploy/package_extension.py
python -m unittest discover -s maintenance
python -m unittest discover -s tests
npm ci
npm test
npx playwright install chromium --no-shell
npm run test:browser
```

测试包的域名为 `portal.example.invalid`，只用于本地测试。正式安装使用 `deploy/init.py` 生成的包。网页和扩展的共用源码在 [extension/start](extension/start)，构建输出在 `build/`、`maintenance/start/` 和 `maintenance/install/package/`。可通过 `CHROMIUM_PATH` 指定允许加载解压扩展的浏览器，`PYTHON` 指定测试解释器。

书签批量迁移采用 [JSON 导入脚本](deploy/import_shortcuts.py)，默认试算，加 `--apply` 才会写入。将书签放在私有 JSON 文件中，试算结果确认无误后再写入。格式和回滚示例见[导入测试](tests/test_import.py)。

```sh
sudo docker compose exec -T maintenance python -I /service/import_shortcuts.py < bookmarks.json
```

## 许可

本项目采用 [MIT 许可证](LICENSE)。数据库保留了部分 [OneNav](https://github.com/helloxz/onenav) 表名以兼容书签存储。仓库包含独立的建表脚本，外部依赖和容器镜像各自遵循其原有许可。
