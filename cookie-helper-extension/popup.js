"use strict";

/**
 * Platform definitions.
 * urls:  array of URLs to query cookies for (covers multiple eTLD+1 domains).
 * keys:  null  → take ALL cookies / [...] → whitelist
 * loginKey: the cookie whose presence confirms login
 *
 * NOTE on weibo: bot 只调 m.weibo.cn 的 endpoint，所以只抓 .weibo.cn 域的 cookie。
 * 不抓 weibo.com 是因为它的 SUB/SUBP 即使字符串一样，server 也认得是桌面域签发，
 * 不会通过 m.weibo.cn 的登录校验，混着抓只会让用户误以为登录了。
 * 用户必须先在浏览器里直接登录 https://m.weibo.cn/，再用扩展抓。
 */
const PLATFORMS = [
  {
    id:       "xhs",
    label:    "小红书",
    emoji:    "📕",
    urls:     ["https://www.xiaohongshu.com"],
    keys:     ["web_session"],
    loginKey: "web_session",
    file:     "bot/auth/xhs-cookies.txt",
  },
  {
    id:       "dy",
    label:    "抖音",
    emoji:    "🎵",
    urls:     ["https://www.douyin.com"],
    keys:     null,   // all
    loginKey: "sessionid",
    file:     "bot/auth/dy-cookies.txt",
  },
  {
    id:       "wb",
    label:    "微博 (m.weibo.cn)",
    emoji:    "🐦",
    urls:     ["https://m.weibo.cn"],
    keys:     ["SUB", "SUBP", "ALF", "SSOLoginState", "XSRF-TOKEN",
               "_T_WM", "WBPSESS", "MLOGIN", "SCF"],
    loginKey: "SUB",
    file:     "bot/auth/wb-cookies.txt",
  },
  {
    id:       "bili",
    label:    "Bilibili",
    emoji:    "📺",
    urls:     ["https://www.bilibili.com"],
    keys:     ["SESSDATA", "DedeUserID", "DedeUserID__ckMd5", "bili_jct"],
    loginKey: "SESSDATA",
    file:     "bot/auth/bili-cookies.txt",
  },
];

/** Return the latest expirationDate (Unix seconds) of the loginKey cookie across all urls, or null. */
async function getLoginCookieExpiry(platform) {
  const buckets = await Promise.all(
    platform.urls.map(u => chrome.cookies.getAll({ url: u }))
  );
  const matches = buckets.flat().filter(c => c.name === platform.loginKey);
  if (matches.length === 0) return null;
  // Pick the longest-lived one (some cookies are session, others have expirationDate).
  let best = null;
  for (const c of matches) {
    const exp = c.expirationDate ?? -1;
    if (best === null || exp > (best.expirationDate ?? -1)) best = c;
  }
  return best.expirationDate ?? null;
}

/**
 * Format expiry info as a human-readable string.
 * Returns { text, level } where level is "ok" | "warn" | "error".
 */
function formatExpiry(expirationDate) {
  if (expirationDate === null) {
    return { text: "⏱ 会话 Cookie（浏览器关闭后立即失效）", level: "warn" };
  }
  const expiry = new Date(expirationDate * 1000);
  const now    = new Date();
  const diffMs = expiry - now;

  if (diffMs <= 0) {
    return { text: "⚠ Cookie 已过期，请重新登录", level: "error" };
  }

  const diffDays  = Math.floor(diffMs / 86400000);
  const diffHours = Math.floor(diffMs / 3600000);
  const diffMins  = Math.floor(diffMs / 60000);

  // Format date: 2026.7.1 10:24
  const y  = expiry.getFullYear();
  const mo = expiry.getMonth() + 1;
  const d  = expiry.getDate();
  const hh = String(expiry.getHours()).padStart(2, "0");
  const mm = String(expiry.getMinutes()).padStart(2, "0");
  const dateStr = `${y}.${mo}.${d} ${hh}:${mm}`;

  let duration, level;
  if (diffDays >= 2) {
    duration = `${diffDays} 天`;
    level = "ok";
  } else if (diffDays === 1) {
    duration = "约 1 天";
    level = "warn";
  } else if (diffHours >= 1) {
    duration = `约 ${diffHours} 小时`;
    level = diffHours < 6 ? "error" : "warn";
  } else {
    duration = `约 ${diffMins} 分钟`;
    level = "error";
  }

  return { text: `⏰ 有效期 ${duration}（${dateStr} 到期）`, level };
}

async function getPlatformCookieString(platform) {
  // Query each URL and merge. Same-name cookies on different domains are kept
  // as a single entry (the longest-lived one wins) — server-side dedup is
  // typically by name, and most platforms send the same value across subdomains.
  const buckets = await Promise.all(
    platform.urls.map(u => chrome.cookies.getAll({ url: u }))
  );
  const all = buckets.flat();
  const filtered = platform.keys
    ? all.filter(c => platform.keys.includes(c.name))
    : all;

  const byName = new Map();
  for (const c of filtered) {
    const prev = byName.get(c.name);
    if (!prev) {
      byName.set(c.name, c);
      continue;
    }
    // Prefer the entry with a later expirationDate (or any non-session entry).
    const prevExp = prev.expirationDate ?? -1;
    const curExp = c.expirationDate ?? -1;
    if (curExp > prevExp) byName.set(c.name, c);
  }
  return [...byName.values()].map(c => `${c.name}=${c.value}`).join("; ");
}

function isLoggedIn(cookieStr, loginKey) {
  if (!cookieStr) return false;
  return cookieStr.split(";").some(pair => {
    const name = pair.trim().split("=")[0];
    return name === loginKey;
  });
}

function renderCard(platform) {
  const card = document.createElement("div");
  card.className = "card";
  card.innerHTML = `
    <div class="card-header">
      <span class="platform-name">${platform.emoji} ${platform.label}</span>
      <span class="badge loading" id="badge-${platform.id}">检测中…</span>
    </div>
    <div class="cookie-box missing" id="cookie-${platform.id}">正在读取…</div>
    <div class="expiry-line" id="expiry-${platform.id}"></div>
    <div class="card-footer">
      <button class="copy-btn" id="btn-${platform.id}" disabled>复制</button>
    </div>
  `;
  return card;
}

async function loadPlatform(platform) {
  const badge  = document.getElementById(`badge-${platform.id}`);
  const box    = document.getElementById(`cookie-${platform.id}`);
  const expiry = document.getElementById(`expiry-${platform.id}`);
  const btn    = document.getElementById(`btn-${platform.id}`);

  let cookieStr = "";
  let expiryTs  = null;
  try {
    [cookieStr, expiryTs] = await Promise.all([
      getPlatformCookieString(platform),
      getLoginCookieExpiry(platform),
    ]);
  } catch (e) {
    badge.textContent = "出错";
    badge.className = "badge no";
    box.textContent = String(e);
    return;
  }

  const loggedIn = isLoggedIn(cookieStr, platform.loginKey);

  badge.textContent = loggedIn ? "已登录 ✓" : "未登录 ✗";
  badge.className = `badge ${loggedIn ? "ok" : "no"}`;

  if (cookieStr) {
    box.textContent = cookieStr;
    box.classList.remove("missing");
    btn.disabled = false;

    // Show expiry only when logged in.
    if (loggedIn) {
      const { text, level } = formatExpiry(expiryTs);
      expiry.textContent = text;
      expiry.className = `expiry-line ${level}`;
    }
  } else {
    box.textContent = `未检测到 ${platform.label} cookie，请先在浏览器中登录`;
    box.classList.add("missing");
  }

  btn.addEventListener("click", async () => {
    try {
      // Re-fetch so the copy is always fresh.
      const fresh = await getPlatformCookieString(platform);
      await navigator.clipboard.writeText(fresh);
      btn.textContent = "已复制 ✓";
      btn.classList.add("success");
      setTimeout(() => {
        btn.textContent = "复制";
        btn.classList.remove("success");
      }, 1800);
    } catch (e) {
      btn.textContent = "复制失败";
      setTimeout(() => { btn.textContent = "复制"; }, 2000);
    }
  });
}

(async () => {
  const container = document.getElementById("cards");
  for (const p of PLATFORMS) {
    container.appendChild(renderCard(p));
  }
  // Load all platforms in parallel.
  await Promise.all(PLATFORMS.map(loadPlatform));
})();
