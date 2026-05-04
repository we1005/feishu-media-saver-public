"""
逐个测试 示例.md 中所有链接的下载能力。
运行方式（从项目根目录）：
    cd XHS-Downloader-master && uv run python ../test_downloads.py
"""
import asyncio
import os
import sys
from pathlib import Path

# ── 路径设置 ──────────────────────────────────────────────────────
REPO_ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(REPO_ROOT))                        # bot 包
sys.path.insert(0, str(REPO_ROOT / "XHS-Downloader-master"))  # XHS

# ── 虚拟飞书凭据（下载测试不需要真实凭据）────────────────────────
os.environ.setdefault("FEISHU_APP_ID",     "cli_test")
os.environ.setdefault("FEISHU_APP_SECRET", "test_secret")
os.environ.setdefault("DOWNLOAD_ROOT",     "tmp")

# ── 导入 bot 模块 ─────────────────────────────────────────────────
from bot.config import load as load_settings          # noqa: E402
from bot.crawler import crawl, CrawlError, LoginRequiredError  # noqa: E402
from bot import url_parser                            # noqa: E402

CASES = [
    # (描述, 原始消息文本)
    ("抖音 live图",
     "8.94 复制打开抖音，看看【iiaoooo的图文作品】命运戏弄小吃家  "
     "[命运戏弄小吃家 - 抖音](https://v.douyin.com/t1kZjOvq72s/) rrE:/ 06/04 u@S.Yz"),
    ("抖音 图文",
     "5.15 复制打开抖音，看看【菲大爷.💋（关必回）的图文作品】# 热门 # 我和我的猫  "
     "[#热门 #我和我的猫 人间无趣，猫是解药，相伴九年.#人你好 - 抖音]"
     "(https://v.douyin.com/yxWloicA5nI/) u@f.Ox kpQ:/ 08/29"),
    ("抖音 视频",
     "7.43 复制打开抖音，看看【子柒的作品】# 重金属摇滚  "
     "[#重金属摇滚 - 抖音](https://v.douyin.com/TQ46dSo3AIw/)"),
    ("小红书 视频",
     "亢奋新一季将加一个新角色💜超绝氛围感 𝗜 𝗵𝗮𝘁𝗲 ... "
     "http://xhslink.com/o/5joItH0J7St  先复制这段内容，再进入【小红书】即可阅读笔记。"),
    ("小红书 图文+实况",
     "胡连馨稀有图合集！ ！ ！ 导演们递本子递本子递本子... "
     "http://xhslink.com/o/5Zzxk6mBneM  复制后直奔【小红书】，笔记等你来翻~"),
    ("小红书 图文无实况",
     "胡连馨🧡抹胸露脐装 共收藏13张图片，剩余7张上传至网... "
     "http://xhslink.com/o/LPcTwMilBP  【小红书】里有精彩内容，快去瞧瞧！"),
    ("微博",
     "[微博正文 - 微博](https://weibo.com/6163077792/5290960627960336)"),
    ("Bilibili 视频",
     "【听说同济大学官网是专门放爬虫佬的？今天5分钟解密同济大学！本视频仅供学习参考-哔哩哔哩】 https://b23.tv/9berHRT"),
]


async def run_case(idx: int, label: str, raw_text: str, settings) -> None:
    print(f"\n{'='*60}")
    print(f"[{idx+1}/{len(CASES)}] {label}")
    print(f"{'='*60}")

    url = url_parser.extract_first_url(raw_text)
    if not url:
        print("  ✗ URL 提取失败")
        return
    print(f"  URL: {url}")

    try:
        parsed = url_parser.parse(url)
    except url_parser.UnsupportedURL as e:
        print(f"  ✗ 平台不支持: {e}")
        return
    print(f"  平台: {parsed.platform}")

    try:
        job_dir, files = await crawl(parsed.platform, parsed.url, settings)
        print(f"  ✓ 下载成功，共 {len(files)} 个文件，保存在 {job_dir}")
        for f in files:
            size_kb = f.stat().st_size // 1024
            print(f"    · {f.name}  ({size_kb} KB)")
    except LoginRequiredError as e:
        print(f"  ✗ 需要登录: {e}")
    except CrawlError as e:
        print(f"  ✗ 下载失败: {e}")
    except Exception as e:
        print(f"  ✗ 意外错误: {type(e).__name__}: {e}")


async def main() -> None:
    settings = load_settings()
    print(f"下载根目录: {settings.download_root}")
    print(f"XHS 后端: {settings.xhs_backend}")
    print(f"抖音后端: {settings.dy_backend}")
    for i, (label, text) in enumerate(CASES):
        await run_case(i, label, text, settings)
    print(f"\n{'='*60}")
    print("测试完成")


if __name__ == "__main__":
    asyncio.run(main())
