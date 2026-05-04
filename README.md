# 飞书媒体转存 Bot

私聊飞书 bot 发一条 **小红书 / 抖音 / 微博 / Bilibili** 的链接，bot 自动下载图片 / 视频 / live 图后发回飞书消息；超过飞书消息体积限制（图片 10MB，文件/视频 30MB）的，转存到指定飞书云空间文件夹并回复 Drive 链接。

小红书、抖音、微博均走**纯 HTTP 后端**（无浏览器），只需粘贴一次 cookie 文件即可；Bilibili 使用 MediaCrawler + Playwright，首次需扫码登录。

## 流程图

```
┌──────────────┐  URL ┌──────────────────────────────────────────────────┐
│ 用户(飞书) ─►│      │  bot 状态机                                       │
└──────────────┘      │                                                  │
                      │  IDLE ──► url_parser ──► crawl()                 │
                      │                              │                   │
                      │           ┌─────────────────┴──────────┐        │
                      │           ▼                            ▼        │
                      │      成功 → 上传媒体           LoginRequired    │
                      │      → 回 image/video/Drive         │           │
                      │                             QR PNG → 用户       │
                      │                             状态 = AWAITING     │
                      │                                   │             │
                      │       用户 "ok" ─► verify cookie                │
                      │            └─► 通过 → 保存 cookie → 重试        │
                      │            └─► 不通过 → 提示重扫                │
                      │                                                  │
                      │       用户 "cancel" → 关闭浏览器，回 IDLE        │
                      │       5min 无回应 → 状态自动作废                 │
                      └──────────────────────────────────────────────────┘
```

## 目录

```
feishu-media-saver/
├── cookie-helper-extension/   # Chrome MV3 扩展，抓 HttpOnly cookie
├── bot/
│   ├── pyproject.toml
│   ├── .env / .env.example
│   ├── _run_crawler.py        # MediaCrawler 子进程入口 + Douyin monkey-patch
│   ├── config.py              # 加载 .env，Settings dataclass
│   ├── url_parser.py          # URL → (platform, normalized_url)
│   ├── crawler.py             # crawl() 路由 + _crawl_mediacrawler subprocess
│   ├── dy_downloader.py       # 抖音纯 HTTP 后端（iesdouyin.com share page）
│   ├── xhs_downloader.py      # 小红书纯 HTTP 后端（XHS-Downloader 库）
│   ├── wb_downloader.py       # 微博纯 HTTP 后端（m.weibo.cn API）
│   ├── cookie_store.py        # 读写 cookie，支持平级和子目录两种路径
│   ├── login_flow.py          # Playwright QR 扫码登录 + 校验
│   ├── state.py               # 每个 chat 的 pending 状态机
│   ├── feishu_uploader.py     # 图片/文件/视频 → IM 或 Drive（lark-oapi SDK）
│   ├── feishu_auth.py         # 备用：user_access_token OAuth（默认不需要）
│   └── main.py                # 飞书长连接事件入口 + 状态路由
├── test_downloads.py          # 本地 7 链接端到端下载测试
├── 架构流程.md
├── 用feishu-cli来测试.md      # lark-cli 端到端自动化测试
└── 需求.md
```

> **第三方依赖（git 排除，需另行下载）**
> - [MediaCrawler-main/](https://github.com/NanmiCoder/MediaCrawler) — Bilibili 走 MediaCrawler 子进程
> - [XHS-Downloader-master/](https://github.com/JoeanAmier/XHS-Downloader) — 小红书纯 HTTP 库
> - 把它们解压到仓库根目录即可（因体积大且各自有独立仓库，已加到 `.gitignore`）

`bot/auth/<platform>/` 在首次扫码后自动生成，里面是 Playwright 用户数据 + cookie 文本，**已加 .gitignore**。

## 接入步骤

### 1. 创建飞书自建应用

1. 打开 [飞书开发者后台](https://open.feishu.cn/app)，创建「企业自建应用」。
2. **凭证与基础信息** 复制 `App ID` 和 `App Secret`，填进 `.env`。
3. **应用能力 → 添加机器人**。
4. **权限管理 → 申请权限**，至少勾上：
   - `im:message`（发消息）
   - `im:message.p2p_msg:readonly`（接收 p2p 消息事件）
   - `im:resource`（上传图片 / 文件）
   - `drive:drive` 或 `drive:file:upload`（写云空间，仅大文件转存需要）
5. **事件订阅** → 切到「使用长连接」（无需公网域名），添加事件 `im.message.receive_v1`。
6. **版本管理与发布** → 创建版本 → 提交审核。租户管理员通过后，bot 才能在飞书里被搜索到 / 私聊。

### 2. 准备云空间转存目录

bot 用 `tenant_access_token` 调 lark-oapi SDK 上传文件，**只能写它自己的云空间**（不能写"我的空间"）。两种做法：

**做法 A（推荐）：bot 自建文件夹**

跑一次下面这个一次性脚本（替换 `APP_ID` / `APP_SECRET`），bot 会在自己空间根目录建一个 `media-saver` 子目录，并把你的账号加为完整权限协作者：

```python
import httpx
APP_ID = "cli_xxx"; APP_SECRET = "xxx"
USER_UNION_ID = "on_xxx"  # 见下面"如何拿 union_id"

t = httpx.post("https://open.feishu.cn/open-apis/auth/v3/tenant_access_token/internal",
               json={"app_id": APP_ID, "app_secret": APP_SECRET}).json()["tenant_access_token"]
H = {"Authorization": f"Bearer {t}", "Content-Type": "application/json"}

root = httpx.get("https://open.feishu.cn/open-apis/drive/explorer/v2/root_folder/meta",
                 headers={"Authorization": f"Bearer {t}"}).json()["data"]["token"]
folder = httpx.post("https://open.feishu.cn/open-apis/drive/v1/files/create_folder",
                    headers=H, json={"name": "media-saver", "folder_token": root}).json()["data"]["token"]
httpx.post(f"https://open.feishu.cn/open-apis/drive/v1/permissions/{folder}/members",
           params={"type": "folder", "need_notification": "false"}, headers=H,
           json={"member_type": "unionid", "member_id": USER_UNION_ID, "perm": "full_access"})
print("FEISHU_DRIVE_FOLDER_TOKEN =", folder)
```

把输出的 token 填进 `bot/.env` 的 `FEISHU_DRIVE_FOLDER_TOKEN`。

> **如何拿 union_id**：装 [lark-cli](https://github.com/larksuite/lark-cli) 后运行
> `lark-cli api GET /open-apis/authen/v1/user_info --as user`

**做法 B：用现有共享文件夹**

如果你有一个能让 bot 编辑的文件夹（比如租户共享空间下的某个目录），直接填 URL 末段的 `fldcnXXX...` 即可。**注意"我的空间"下的文件夹不行**——它必须 bot 也有编辑权限。

### 3. 准备 Cookie

小红书、抖音、微博使用纯 HTTP 后端，**无需扫码，只需粘贴 cookie 文件**。

1. 安装 [cookie-helper-extension/](cookie-helper-extension/)（Chrome MV3 扩展）。
2. 在浏览器里登录各平台，点扩展弹窗 → 复制 cookie 字符串。
3. 分别保存为：

```
bot/auth/xhs-cookies.txt    # 含 web_session=...
bot/auth/dy-cookies.txt     # 含 sessionid=... uid_tt=...
bot/auth/wb-cookies.txt     # 含 SUB=...
```

Bilibili 不支持平级 cookie 文件，首次发链接时 bot 会自动发二维码引导扫码登录。

### 4. 启动 bot

```bash
cd bot
cp .env.example .env
# 编辑 .env：填 FEISHU_APP_ID / FEISHU_APP_SECRET / FEISHU_DRIVE_FOLDER_TOKEN

uv sync                                   # 安装依赖
uv run playwright install chromium        # 安装浏览器内核（Bilibili 扫码用）
uv run python -m bot.main                 # 启动，看到 "starting Feishu long-connection client..."
```

### 5. 在飞书里测试

| 输入 | 期望行为 |
|---|---|
| 一条小红书图文/视频链接 | 直接下载（读 `bot/auth/xhs-cookies.txt`），把图片/视频发回 |
| 一条抖音视频/图文链接 | 直接下载（读 `bot/auth/dy-cookies.txt`），把媒体发回 |
| 一条微博链接 | 直接下载（读 `bot/auth/wb-cookies.txt`），把图片/视频发回 |
| 一条 Bilibili 链接（首次） | bot 发 Bilibili 二维码，扫码 + 确认 → 回 `ok` → 自动下载 |
| 一条 ≤30MB 视频 | 发视频消息，可在线播放 |
| 一条大文件（>30MB） | 上传到云空间，回 Drive 链接 |
| 在扫码等待中再发新 URL | bot 记下新链接，等 ok 后下载 |
| 在扫码等待中回 `cancel` | bot 取消并关闭浏览器 |
| 5 分钟内未回复 ok/cancel | 状态自动作废，再发 URL 触发新一轮 |
| 非支持平台 URL | 回复"暂不支持的平台链接" |

## Cookie 失效后的体验

cookie 过期时：你照常发链接 → bot 检测到"登录失效" → 更新对应平台的 cookie 文件后重试。对于 Bilibili，bot 会自动发新二维码引导扫码。

## 本地测试

### 直接跑爬虫（不经飞书）

```bash
cd XHS-Downloader-master
uv run python ../test_downloads.py
```

运行 [test_downloads.py](test_downloads.py) 中的 7 个示例链接（3 抖音 + 3 小红书 + 1 微博），输出每条结果和下载文件列表。需要 `bot/auth/` 下的有效 cookie 文件。

### 端到端测试（用 lark-cli 自动发消息）

不必手动打开飞书 App——用 [lark-cli](https://github.com/larksuite/lark-cli) 在命令行直接给 bot 发消息验证整条链路（接收 → 爬 → 上传 → 回复）。完整流程见 [用feishu-cli来测试.md](用feishu-cli来测试.md)。一句话版本：

```bash
# 启动 bot
uv run --project bot python -m bot.main > /tmp/feishu-bot.log 2>&1 &

# 用 lark-cli 给 bot 发条抖音链接
lark-cli im +messages-send --as user \
  --chat-id "<你和 bot 的 P2P chat_id>" \
  --text "7.43 复制打开抖音… https://v.douyin.com/TQ46dSo3AIw/"

# 看日志
tail -f /tmp/feishu-bot.log
```

## 故障排查

- **`Missing required env var: FEISHU_APP_ID`**：`.env` 没找到。`bot/.env` 或仓库根 `.env` 都能被读到。
- **`LoginRequiredError` 但 cookie 文件已存在**：确认文件名没有多余空格（如 `dy-cookies.txt ` 末尾空格），用 `mv` 重命名修正。
- **抖音下载返回空文件**：通常是 `iesdouyin.com` 链接过期或内容已删除，原链接重新分享一次再试。
- **微博"登录失效"**：`SUB` cookie 已过期，重新从浏览器扩展复制并覆盖 `bot/auth/wb-cookies.txt`。
- **二维码发出来后扫不出**：点开飞书消息里的图片放大后扫；或临时投屏到电脑屏幕。
- **回复 ok 后总说"未检测到登录态"**：手机扫码后还要在 App 里**点击确认登录**，再等几秒后回 ok。
- **`下载完成但未找到媒体文件`**：链接确实没有图/视频（纯文字笔记、已下架内容等）。
- **Drive 上传 `1061004 forbidden`**：bot 对目标文件夹无写权限。如果文件夹在「我的空间」下，bot 永远写不了——按上面"做法 A"让 bot 在自己空间下建一个文件夹。
- **Drive 上传 `99991663`**：旧版错误码同上，处理思路一样。
- **想强制重新扫码某平台（Bilibili）**：删除 `bot/auth/<platform>/`，下次再发该平台链接即重走扫码流程。

## 不在范围内的事

- 群聊 / @bot（当前只处理 p2p 消息）。
- 多用户同时扫码（每个 chat 内单平台串行；不同 chat 之间互不影响）。
- 视频转码 / 分辨率切换（直接转发原始流）。
- 自动续 cookie / 防风控。
