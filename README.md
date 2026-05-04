# Muti-Crawler  Feishu Bot

私聊飞书 bot 发一条 **小红书 / 抖音 / 微博 / Bilibili** 的链接，bot 自动下载图片 / 视频 / live 图后发回飞书消息；超过飞书消息体积限制（图片 10MB，文件/视频 30MB）的，转存到指定飞书云空间文件夹并回复 Drive 链接。

四个平台**全部走纯 HTTP 后端**（无浏览器），只需粘贴一次 cookie 文件即可：
- 小红书 → [`XHS-Downloader-master/`](https://github.com/JoeanAmier/XHS-Downloader)（直接 import）
- 抖音 → `bot/dy_downloader.py` + vendored a_bogus 签名
- 微博 → `bot/wb_downloader.py`（纯 requests）
- Bilibili → [yutto](https://github.com/yutto-dev/yutto) (subprocess)，wbi 签名 + ffmpeg 合并 DASH 流，自带弹幕/字幕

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
│   ├── bili_downloader.py     # Bilibili 后端（subprocess 调 yutto）
│   ├── cookie_store.py        # 读写 cookie，支持平级和子目录两种路径
│   ├── login_flow.py          # Playwright QR 扫码登录 + 校验
│   ├── state.py               # 每个 chat 的 pending 状态机
│   ├── feishu_uploader.py     # 图片/文件/视频 → IM 或 Drive（lark-oapi SDK）
│   ├── feishu_auth.py         # 备用：user_access_token OAuth（默认不需要）
│   └── main.py                # 飞书长连接事件入口 + 状态路由
└── test_downloads.py          # 本地 8 链接端到端下载测试（3 抖音 + 3 小红书 + 1 微博 + 1 Bilibili）
```

> **第三方依赖（git 排除，需另行下载）**
> - [XHS-Downloader-master/](https://github.com/JoeanAmier/XHS-Downloader) — 小红书纯 HTTP 库（被 `bot/xhs_downloader.py` 通过 `sys.path` 直接 import）
> - [yutto-2.2.0/](https://github.com/yutto-dev/yutto) — Bilibili 下载工具（纯 HTTP + wbi 签名）。首次需 `cd yutto-2.2.0 && uv sync`，系统需 `ffmpeg`
> - [MediaCrawler-main/](https://github.com/NanmiCoder/MediaCrawler) — 仅作为兜底（默认关，详见下方"MediaCrawler 兜底"）
> - 解压到仓库根目录即可，已加到 `.gitignore`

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

四个平台都用 cookie 文件鉴权，**无需扫码，粘贴 cookie 即可**。

1. 安装 [cookie-helper-extension/](cookie-helper-extension/)（Chrome MV3 扩展）。
2. 在浏览器里登录各平台，点扩展弹窗 → 复制 cookie 字符串。
3. 分别保存为（**已加入 `.gitignore`**）：

```
bot/auth/xhs-cookies.txt    # 含 web_session=...
bot/auth/dy-cookies.txt     # 含 sessionid=... uid_tt=... __ac_signature=...
bot/auth/wb-cookies.txt     # 含 SUB=... SUBP=... _T_WM=... WBPSESS=...（必须在 m.weibo.cn 域登录后抓）
bot/auth/bili-cookies.txt   # 含 SESSDATA=...（不带这个只能下 720P；含了能下 1080P）
```

> **微博特别注意**：扩展抓 cookie 必须在 https://m.weibo.cn 域上**直接登录一次**——只在 weibo.com 桌面站登录的会话，m.weibo.cn 的 SUB 不被服务端认可，bot 仍会被踢回登录页。详见 [cookie-helper-extension/抓cookie方式对比.md](cookie-helper-extension/抓cookie方式对比.md)。

### 4. 启动 bot

```bash
# bot 自身依赖
cd bot
cp .env.example .env
# 编辑 .env：填 FEISHU_APP_ID / FEISHU_APP_SECRET / FEISHU_DRIVE_FOLDER_TOKEN
uv sync
cd ..

# Bilibili 后端 (yutto) 自己的 venv
cd yutto-2.2.0 && uv sync && cd ..

# 系统依赖：ffmpeg（yutto 合并 DASH 流必需）
brew install ffmpeg          # macOS
# apt install ffmpeg         # Linux

# 启动
uv run --project bot python -m bot.main   # 看到 "starting Feishu long-connection client..."
```

> 如果只用 cookie 文件，**不需要装 Playwright/Chromium**。`bot/login_flow.py` 的 QR 扫码登录流程仅作为应急（`bot/auth/<platform>/` 目录有 cookie 时不触发）。

### 5. 在飞书里测试

| 输入 | 期望行为 |
|---|---|
| 一条小红书图文/视频链接 | 直接下载（读 `bot/auth/xhs-cookies.txt`），把图片/视频发回 |
| 一条抖音视频/图文/live 链接 | 直接下载（读 `bot/auth/dy-cookies.txt`），live photo 同时拿到静态图 + clip mp4 |
| 一条微博链接 | 直接下载（读 `bot/auth/wb-cookies.txt`），把图片/视频发回 |
| 一条 Bilibili 链接 | 直接下载（读 `bot/auth/bili-cookies.txt`，subprocess 调 yutto），1080P + 弹幕 + 字幕 |
| 一条 ≤30MB 视频 | 发视频消息，可在线播放 |
| 一条大文件（>30MB） | 上传到云空间，回 Drive 链接 |
| 在扫码等待中再发新 URL | bot 记下新链接，等 ok 后下载 |
| 在扫码等待中回 `cancel` | bot 取消并关闭浏览器 |
| 5 分钟内未回复 ok/cancel | 状态自动作废，再发 URL 触发新一轮 |
| 非支持平台 URL | 回复"暂不支持的平台链接" |

## Cookie 失效后的体验

cookie 过期时：你照常发链接 → bot 检测到"登录失效"并提示需要更新 → 用扩展重抓对应平台 cookie 覆盖到 `bot/auth/<platform>-cookies.txt` → 再发一次链接即可。四个平台流程一致。

## 本地测试

### 直接跑爬虫（不经飞书）

```bash
cd XHS-Downloader-master
uv run python ../test_downloads.py
```

运行 [test_downloads.py](test_downloads.py) 中的 8 个示例链接（3 抖音 + 3 小红书 + 1 微博 + 1 Bilibili），输出每条结果和下载文件列表。需要 `bot/auth/` 下的有效 cookie 文件，以及 `yutto-2.2.0/.venv` 已经 `uv sync` 过。

### 端到端测试（用 lark-cli 自动发消息）

不必手动打开飞书 App——用 [lark-cli](https://github.com/larksuite/lark-cli) 在命令行直接给 bot 发消息验证整条链路（接收 → 爬 → 上传 → 回复）。一句话版本：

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

## MediaCrawler 兜底（默认关）

bot 路由优先级：

| 平台 | 主后端 | 兜底 |
|---|---|---|
| 小红书 | `XHS-Downloader-master/`（直接 import） | MediaCrawler 子进程（仅 CDP 模式有效） |
| 抖音 | `bot/dy_downloader.py` + vendored a_bogus | 同上 |
| 微博 | `bot/wb_downloader.py`（纯 requests） | 同上 |
| Bilibili | `yutto-2.2.0/.venv/bin/yutto` (subprocess) | 同上 |

> **`MEDIACRAWLER_FALLBACK` 默认 `false`，必须配合"已登录抖音/小红书/微博的 Chrome + CDP 模式"才有意义。**

### 为什么默认关

我们对 `示例.md` 的 7 条 case 单独跑过 native MediaCrawler（headless cookie-login 模式）：**0/7 通过**。原因：

- 抖音：[`MediaCrawler-main/media_platform/douyin/login.py`](MediaCrawler-main/media_platform/douyin/login.py) `popup_login_dialog` 在 cookie 模式下 30 秒超时；即便 bot 用 monkey-patch 跳过它，下游 API 调用也会被风控（`account blocked`）。
- 小红书：`get_note_by_id_from_html` 抛 `KeyError`（HTML schema 在 headless + 短 cookie 上下文下被风控页面替换）。
- 微博：`$render_data value not found`（同上风控视图）。

**根因**：MediaCrawler 设计上[依赖浏览器算签名](https://github.com/NanmiCoder/MediaCrawler#-技术原理)（"无需 JS 逆向"），cookie 注入跳过了 Douyin 反风控 JS 写入 `localStorage.xmst`(msToken) 的步骤——`a_bogus` 签名缺关键材料就过不了 API 关。

主后端走的是另一条路（自己用 vendored Python 算 a_bogus），不依赖浏览器，所以能跑通。

### 如果要启用兜底，必须满足

1. **本机装 Chrome**（version ≥ 144），见 [MediaCrawler README](MediaCrawler-main/README.md#-chrome-浏览器配置推荐)
2. **启动 Chrome 时开启远程调试**：地址栏访问 `chrome://inspect/#remote-debugging` 勾选 *"Allow remote debugging for this browser instance"*；显示 `Server running at: 127.0.0.1:9222` 即就绪
3. **在那个 Chrome 里手动登录**小红书 / 抖音 / 微博三个站点（保持 Chrome 进程一直开着）
4. **改 MediaCrawler 配置**：`MediaCrawler-main/config/base_config.py` 设 `ENABLE_CDP_MODE = True`、`ENABLE_GET_MEIDAS = True`
5. **bot 配置**：`bot/.env` 设 `MEDIACRAWLER_FALLBACK=true`

满足以上条件后，主后端失败的 case 会自动尝试 MediaCrawler，通过你那个真 Chrome 借登录态算签名 → 大概率能救回来。

### 不满足以上条件不要开

`MEDIACRAWLER_FALLBACK=true` 但没配 CDP Chrome → 每次主后端失败，bot 会启 headless Playwright 跑 30~120 秒最终也失败 → **白浪费时间**。所以默认 `false`。

Bilibili 主后端是 [yutto](https://github.com/yutto-dev/yutto)（同样纯 HTTP + 自己实现 wbi 签名 + ffmpeg 合并 DASH 流），不依赖 MediaCrawler。`yutto-2.2.0/` 子目录有自己的 `.venv`，首次需 `cd yutto-2.2.0 && uv sync`。系统需安装 `ffmpeg`。

---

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
- **`主后端 (xxx) 失败 / MediaCrawler 兜底也失败`**：99% 是 `MEDIACRAWLER_FALLBACK=true` 但没启用 CDP Chrome。要么按上方"MediaCrawler 兜底"配齐 CDP，要么在 `bot/.env` 设回 `MEDIACRAWLER_FALLBACK=false`。

## TODO

### 🎯 支持交互式飞书卡片选择视频清晰度

**动机**：抖音视频实际有 11 档可选（H.264/H.265 × 540p/720p × 多档码率，0.4–2.2 Mbps），B 站 yutto 默认列出 8 档。当前两个后端都写死了"分辨率优先"策略——但用户场景不同：
- 飞书 IM 视频上限 30 MB → 大文件想下小一档
- 飞书 Drive 转存 → 想直接拿原画质
- 流量受限场景 → 想要 H.265 最低码率

**做法**：

1. **两步流程**：
   - bot 收到链接后 **先 probe**（不下载）→ 调主后端的 metadata 接口拿全部档位
   - 发飞书[消息卡片](https://open.feishu.cn/document/uAjLw4CM/ukTMukTMukTM/feishu-cards/quick-start) (`msg_type=interactive`)，每档一个按钮（带分辨率/码率/大小标签）
   - 用户点按钮 → 飞书 callback → bot 用对应档位 URL 下载

2. **涉及改动**：
   - [bot/dy_downloader.py](bot/dy_downloader.py) / [bot/bili_downloader.py](bot/bili_downloader.py) — 拆出 `probe(url)` 返回 `[(label, gear_id, size, ...)]` 不下载、`download_with_gear(gear_id)` 实际拉流
   - [bot/state.py](bot/state.py) — 加 `AWAITING_QUALITY` 状态，把 metadata 持久化到 chat 状态
   - [bot/main.py](bot/main.py) — 注册 `card.action.trigger` 事件 handler（lark-oapi long-connection 模式可以收 card action）
   - [bot/feishu_uploader.py](bot/feishu_uploader.py) — 加 `send_quality_card(message_id, options)` 帮忙渲染卡片

3. **复杂度**：中。lark-oapi `EventDispatcherHandler` 已支持 [card.action.trigger 事件](https://open.feishu.cn/document/uAjLw4CM/ukTMukTMukTM/event/card-callback-communication)，状态机里加个 phase 即可，不需要改长连接模式。

4. **平台覆盖**：
   - ✅ 抖音 — `aweme_detail.video.bit_rate[]` 全在响应里
   - ✅ Bilibili — yutto `--video-quality` 参数已支持，但当前是命令行选；要改成两步需要拆 yutto subprocess（先 probe 再 download）
   - ⚠️ 小红书 — `XHS-Downloader` 内部按 `video_preference` 选档，外层暴露不直接，要改第三方库（或不支持，对小红书不弹卡片）
   - ⚠️ 微博 — `pic.large.url` 单档，无意义

---

## 不在范围内的事

- 群聊 / @bot（当前只处理 p2p 消息）。
- 多用户同时扫码（每个 chat 内单平台串行；不同 chat 之间互不影响）。
- 视频转码 / 分辨率切换（直接转发原始流）。
- 自动续 cookie / 防风控。
