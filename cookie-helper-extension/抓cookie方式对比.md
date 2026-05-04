# 抓 cookie 方式对比

## 问题

> https://github.com/JoeanAmier/TikTokDownloader/blob/master/docs/Cookie%E8%8E%B7%E5%8F%96%E6%95%99%E7%A8%8B.md
> 这两种抓 cookie 的方式有什么不同？

---

## 回答

那篇文档写的是 **两种从抖音网页抓 cookie 的手动方法**。核心差异其实就一行：能不能拿到 **HttpOnly** cookie。

### 两种方法对比

| 维度 | 方法一：Network 抓包 | 方法二：Console `document.cookie` |
|---|---|---|
| 操作路径 | F12 → Network → 过滤 `cookie-name:odin_tt` → 触发评论加载 → 在请求头里复制 Cookie | F12 → Console → 输入 `document.cookie` → 复制 |
| 数据来源 | 浏览器**真实发出**的请求头（已经被浏览器自动拼好） | JS 运行时能读到的 cookie 集合 |
| 能拿到 HttpOnly cookie? | ✅ 能 | ❌ 不能 |
| 关键 cookie 完整度 | 完整 | 经常漏 `passport_csrf_token`、`sessionid_ss` 等鉴权字段 |

文档里那句"验证 Cookie 是否包含 `passport_csrf_token` 和 `odin_tt`，缺了就刷新评论再来一次"——其实就是在打补丁应付 **HttpOnly 拿不到** 的问题。但 `passport_csrf_token` 在大多数情况下就是 HttpOnly 的，所以方法二原理上就**抓不全**，作者明确把方法一标为推荐就是这个原因。

### 跟项目现有方式比

项目里有 [cookie-helper-extension/](.)（Chrome MV3 扩展）。它走的是 `chrome.cookies` API，这是浏览器**扩展特权**——所有 cookie（包括 HttpOnly）都能直接拿。所以严格强于上面两种：

| 方式 | HttpOnly | 操作 | 可重复性 |
|---|---|---|---|
| Network 抓包 | ✅ | F12 + 过滤 + 触发请求 | 低（每次都要操作一遍） |
| `document.cookie` | ❌ | 一句命令 | 低（缺字段时要反复试） |
| **项目的 MV3 扩展** | ✅ | **点扩展弹窗 → 复制** | **高（每次相同步骤）** |

实际证据：`bot/auth/dy-cookies.txt` 现在 6273 字节，含 `__ac_nonce`、`__ac_signature`、`s_v_web_id` 等典型 HttpOnly 字段——这就是扩展抓的产物，case 1-3 抖音全通也印证了它是完整版。

### 推荐

继续用 `cookie-helper-extension/`。TikTokDownloader 那篇文档里的方法一只是**没有扩展时的兜底方案**——开 DevTools 抓包很麻烦而且容易漏。微博 cookie 之所以容易失效，最可能的原因就是当初是用类似"方法二"那种 `document.cookie` 抓的，没拿到 `SUBP`（HttpOnly），用扩展重抓一次就行。
