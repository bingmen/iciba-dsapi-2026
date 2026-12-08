import argparse
import json
import logging
import time
from datetime import datetime, timedelta
from pathlib import Path
from urllib.parse import urlparse
from zoneinfo import ZoneInfo

import requests

# 输出路径基准目录（脚本所在目录）
BASE_DIR = Path(__file__).parent

# API 基础地址
API_URL = "http://open.iciba.com/dsapi/?date={date}"

# 时区
TZ = ZoneInfo("Asia/Shanghai")

# 最早允许的日期
MIN_DATE = datetime(2018, 1, 1, tzinfo=TZ).date()

# 默认往前追溯天数（含当天共 10 天）
DEFAULT_DAYS = 10

# 网络请求重试间隔（秒），共重试 3 次
RETRY_DELAYS = [1, 2, 4]

# 网络请求超时（秒）
REQUEST_TIMEOUT = 30

# 资源下载失败时的默认后缀
DEFAULT_EXT = ".bin"

# 图片字段名到输出文件前缀的映射（保证顺序固定）
IMAGE_FIELDS = {
    "fenxiang_img": "fenxiang",
    "picture": "picture",
    "picture2": "picture2",
    "picture3": "picture3",
    "picture4": "picture4",
}

# 日志配置
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s",
    datefmt="%Y-%m-%d %H:%M:%S",
)
logger = logging.getLogger("iciba-dsapi")


# ---------------------------------------------------------------------------
# 时间与日期工具
# ---------------------------------------------------------------------------

def today_shanghai():
    """返回 Asia/Shanghai 时区的当前日期（date 对象）。"""
    return datetime.now(TZ).date()


def now_str_shanghai():
    """返回 Asia/Shanghai 时区的当前时间格式化字符串。"""
    return datetime.now(TZ).strftime("%Y-%m-%d %H:%M:%S")


def parse_date(value, field_name):
    """解析 YYYY-MM-DD 格式字符串为 date 对象，非法则抛出 ValueError。"""
    try:
        return datetime.strptime(value, "%Y-%m-%d").date()
    except (ValueError, TypeError):
        raise ValueError(f"{field_name} 格式非法，应为 YYYY-MM-DD：{value!r}")


def resolve_date_range(startdate_str, enddate_str):
    """
    根据入参补全并校验日期范围。
    留空时按默认值补全（enddate=今天，startdate=enddate 往前 9 天），
    然后校验：startdate >= 2018-01-01、enddate <= 今天、startdate <= enddate。
    校验失败抛出 ValueError。
    """
    today = today_shanghai()

    # 补全 enddate
    if enddate_str:
        enddate = parse_date(enddate_str, "--enddate")
    else:
        enddate = today

    # 补全 startdate
    if startdate_str:
        startdate = parse_date(startdate_str, "--startdate")
    else:
        startdate = enddate - timedelta(days=DEFAULT_DAYS - 1)

    # 校验
    if startdate < MIN_DATE:
        raise ValueError(f"startdate 不能早于 {MIN_DATE}，当前为 {startdate}")
    if enddate > today:
        raise ValueError(f"enddate 不能晚于当前日期 {today}，当前为 {enddate}")
    if startdate > enddate:
        raise ValueError(f"startdate({startdate}) 不能晚于 enddate({enddate})")

    return startdate, enddate


def iter_dates(startdate, enddate):
    """生成 [startdate, enddate] 闭区间内的每日 date 序列。"""
    cur = startdate
    while cur <= enddate:
        yield cur
        cur += timedelta(days=1)


# ---------------------------------------------------------------------------
# 输出路径工具
# ---------------------------------------------------------------------------

def year_json_dir(year):
    """返回指定年份的单日 JSON 归档目录 Path 对象。"""
    return BASE_DIR / f"dsapi-json-{year}"


def year_tts_dir(year):
    """返回指定年份的 TTS 音频目录 Path 对象。"""
    return BASE_DIR / f"dsapi-tts-{year}"


def year_img_dir(prefix, year):
    """返回指定图片类型（prefix）与年份的图片目录 Path 对象。"""
    return BASE_DIR / f"dsapi-{prefix}-{year}"


def year_json_path(year):
    """返回指定年份的汇总 JSON 文件 Path 对象。"""
    return BASE_DIR / f"dsapi-json-{year}.json"


def year_md_path(year):
    """返回指定年份的 README Markdown 文件 Path 对象。"""
    return BASE_DIR / f"README-dsapi-{year}.md"


def find_daily_json(year, date_str):
    """
    在 dsapi-json-{year}/ 中查找任意 dsapi-*-{date}.json 文件。
    存在则返回第一个匹配的 Path，否则返回 None。
    """
    d = year_json_dir(year)
    if not d.is_dir():
        return None
    for p in d.glob(f"dsapi-*-{date_str}.json"):
        if p.is_file():
            return p
    return None


def url_suffix(url):
    """
    从 URL 提取文件后缀（含点，如 .mp3 / .jpg）。
    解析失败或无后缀时返回 DEFAULT_EXT。
    """
    if not url:
        return DEFAULT_EXT
    try:
        path = urlparse(url).path
    except ValueError:
        return DEFAULT_EXT
    suffix = Path(path).suffix
    # 过滤异常长后缀（避免把奇怪路径当后缀）
    if suffix and len(suffix) <= 10:
        return suffix
    return DEFAULT_EXT


# ---------------------------------------------------------------------------
# 网络请求工具
# ---------------------------------------------------------------------------

def http_get_with_retry(url, is_json):
    """
    带重试的 GET 请求。
    is_json=True 时返回解析后的 JSON 对象；否则返回响应内容 bytes。
    最多重试 3 次（间隔 1s/2s/4s），全部失败返回 None。
    """
    last_err = None
    for attempt, delay in enumerate([0] + RETRY_DELAYS):
        if delay:
            time.sleep(delay)
        try:
            resp = requests.get(url, timeout=REQUEST_TIMEOUT)
            if resp.status_code != 200:
                last_err = f"HTTP {resp.status_code}"
                logger.warning("请求 %s 失败（第 %d 次）：%s", url, attempt + 1, last_err)
                continue
            if is_json:
                return resp.json()
            return resp.content
        except (requests.RequestException, ValueError) as e:
            last_err = str(e)
            logger.warning("请求 %s 失败（第 %d 次）：%s", url, attempt + 1, last_err)
    logger.error("请求 %s 最终失败：%s", url, last_err)
    return None


def fetch_daily_json(date_str):
    """请求 API 获取指定日期的 JSON 对象；失败返回 None。"""
    url = API_URL.format(date=date_str)
    return http_get_with_retry(url, is_json=True)


def download_resource(url, out_path, label):
    """
    下载单个资源（音频/图片）到 out_path。
    已存在则跳过；下载失败返回 False；成功（或已存在）返回 True。
    """
    if not url:
        return False
    if out_path.is_file():
        logger.info("跳过已存在：%s", out_path.name)
        return True

    content = http_get_with_retry(url, is_json=False)
    if content is None:
        logger.error("下载 %s 失败：%s", label, url)
        return False

    try:
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_bytes(content)
    except OSError as e:
        logger.error("写入 %s 失败：%s", out_path, e)
        return False

    logger.info("已下载 %s：%s", label, out_path.name)
    return True


# ---------------------------------------------------------------------------
# 下载每日归档（JSON + 资源）
# ---------------------------------------------------------------------------

def download_daily_assets(data, date_str, year, sid):
    """
    根据单日 JSON 对象下载 TTS 与各类图片资源。
    - TTS -> dsapi-tts-{year}/tts-{sid}-{date}.{后缀}
    - fenxiang_img -> dsapi-fenxiang-{year}/fenxiang-{sid}-{date}.{后缀}
    - picture/picture2/picture3/picture4 -> dsapi-{field}-{year}/{field}-{sid}-{date}.{后缀}
    """
    # TTS 音频
    tts_url = data.get("tts")
    if tts_url:
        out = year_tts_dir(year) / f"tts-{sid}-{date_str}{url_suffix(tts_url)}"
        download_resource(tts_url, out, "TTS")

    # 图片资源
    for field, prefix in IMAGE_FIELDS.items():
        url = data.get(field)
        if not url:
            continue
        out = year_img_dir(prefix, year) / f"{prefix}-{sid}-{date_str}{url_suffix(url)}"
        download_resource(url, out, prefix)


def download_archives(startdate, enddate):
    """
    下载 [startdate, enddate] 区间内所有单日 JSON 归档及其资源。
    - 已存在对应 JSON 文件的日期跳过请求（但缺失的资源仍会补下载）
    - 最终失败的日期记录日志并继续
    返回实际写入的新 JSON 文件 Path 列表。
    """
    new_files = []
    for d in iter_dates(startdate, enddate):
        date_str = d.strftime("%Y-%m-%d")
        year = d.strftime("%Y")

        existing = find_daily_json(year, date_str)
        if existing is not None:
            logger.info("跳过已存在：%s", existing.name)
            # 已存在 JSON，但仍尝试补下载缺失资源
            try:
                data = json.loads(existing.read_text(encoding="utf-8"))
            except (OSError, ValueError) as e:
                logger.error("读取 %s 失败：%s", existing, e)
                continue
            sid = str(data.get("sid") or "0000")
            download_daily_assets(data, date_str, year, sid)
            continue

        data = fetch_daily_json(date_str)
        if data is None:
            logger.error("最终失败，跳过日期：%s", date_str)
            continue

        sid = str(data.get("sid") or "0000")
        out_dir = year_json_dir(year)
        out_dir.mkdir(parents=True, exist_ok=True)
        out_path = out_dir / f"dsapi-{sid}-{date_str}.json"

        try:
            out_path.write_text(
                json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8"
            )
        except OSError as e:
            logger.error("写入 %s 失败：%s", out_path, e)
            continue

        logger.info("已写入：%s", out_path.name)
        new_files.append(out_path)

        # 下载关联资源
        download_daily_assets(data, date_str, year, sid)

    return new_files


# ---------------------------------------------------------------------------
# 年度汇总 JSON
# ---------------------------------------------------------------------------

def rebuild_year_json(year):
    """
    全量重建 dsapi-json-{year}.json。
    扫描 dsapi-json-{year}/dsapi-{sid}-{date}.json，
    主排序 sid 升序（不去重），次排序 date 升序；sid 缺失时视为空串。
    """
    d = year_json_dir(year)
    if not d.is_dir():
        logger.warning("目录不存在，跳过汇总：%s", d)
        return

    records = []
    for p in sorted(d.glob("dsapi-*-*.json")):
        if not p.is_file():
            continue
        try:
            obj = json.loads(p.read_text(encoding="utf-8"))
        except (OSError, ValueError) as e:
            logger.error("读取 %s 失败：%s", p, e)
            continue
        records.append(obj)

    def sort_key(obj):
        """排序键：(sid 升序, dateline 升序)，sid 缺失时视为空串。"""
        sid = obj.get("sid")
        sid_key = str(sid) if sid else ""
        dateline = str(obj.get("dateline") or "")
        return (sid_key, dateline)

    records.sort(key=sort_key)

    out = year_json_path(year)
    try:
        out.write_text(
            json.dumps(records, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        logger.info("已生成汇总：%s（%d 条）", out.name, len(records))
    except OSError as e:
        logger.error("写入 %s 失败：%s", out, e)


# ---------------------------------------------------------------------------
# 年度 Markdown
# ---------------------------------------------------------------------------

def escape_cell(value):
    """表格单元格转义：None/空显示 -，| 转义为 \\|，换行替换为空格。"""
    if value is None:
        return "-"
    text = str(value)
    if text.strip() == "":
        return "-"
    text = text.replace("\r", " ").replace("\n", " ")
    text = text.replace("|", "\\|")
    return text


def render_md(year, records):
    """
    根据年度 JSON 数组生成 README Markdown 文本。
    表头固定，每行为一条记录；空字段显示 -。
    """
    lines = []
    lines.append(f"# 词霸每日一句 - {year}")
    lines.append("")
    lines.append(f"> 最后更新: {now_str_shanghai()} UTC+8")
    lines.append("")
    lines.append("| 编号 | 日期 | 每日一句 | 中文释义 | 中文解读 | 朗读 | 分享图 |")
    lines.append("| :---: | :---: | :--- | :--- | :--- | :---: | :---: |")

    for obj in records:
        sid = escape_cell(obj.get("sid"))
        dateline = escape_cell(obj.get("dateline"))
        content = escape_cell(obj.get("content"))
        note = escape_cell(obj.get("note"))
        translation = escape_cell(obj.get("translation"))

        # 朗读列：tts 存在则生成链接，否则 -
        tts = obj.get("tts")
        tts_cell = f"[TTS]({tts})" if tts else "-"

        # 分享图列：fenxiang_img 存在则生成图片链接，否则 -
        fenxiang_img = obj.get("fenxiang_img")
        if fenxiang_img:
            img_cell = f"[![{escape_cell(dateline)}]({fenxiang_img})]({fenxiang_img})"
        else:
            img_cell = "-"

        lines.append(
            f"| {sid} | {dateline} | {content} | {note} | {translation} | {tts_cell} | {img_cell} |"
        )

    lines.append("")
    return "\n".join(lines)


def rebuild_year_md(year):
    """读取 dsapi-json-{year}.json 并生成 README-dsapi-{year}.md。"""
    src = year_json_path(year)
    if not src.is_file():
        logger.warning("汇总 JSON 不存在，跳过 MD：%s", src)
        return

    try:
        records = json.loads(src.read_text(encoding="utf-8"))
    except (OSError, ValueError) as e:
        logger.error("读取 %s 失败：%s", src, e)
        return

    md_text = render_md(year, records)
    out = year_md_path(year)
    try:
        out.write_text(md_text, encoding="utf-8")
        logger.info("已生成 MD：%s", out.name)
    except OSError as e:
        logger.error("写入 %s 失败：%s", out, e)


def need_rebuild(year, has_new_files):
    """
    判断是否需要重建该年度汇总。
    条件：本年度写入新单日文件，或年度汇总 JSON / README MD 不存在。
    """
    if has_new_files:
        return True
    if not year_json_path(year).is_file():
        return True
    if not year_md_path(year).is_file():
        return True
    return False


# ---------------------------------------------------------------------------
# 入口
# ---------------------------------------------------------------------------

def main():
    """脚本入口：解析参数、下载归档、按需重建年度汇总 JSON 与 MD。"""
    parser = argparse.ArgumentParser(description="下载金山词霸每日一句历史数据归档")
    parser.add_argument(
        "--startdate", required=False, help="开始日期 YYYY-MM-DD（默认 enddate 往前 9 天）"
    )
    parser.add_argument(
        "--enddate", required=False, help="结束日期 YYYY-MM-DD（默认今天）"
    )
    args = parser.parse_args()

    # 补全并校验日期范围，失败报错退出
    try:
        startdate, enddate = resolve_date_range(args.startdate, args.enddate)
    except ValueError as e:
        parser.error(str(e))
        return  # parser.error 会 sys.exit(2)，此处仅作保护

    logger.info("日期范围：%s ~ %s", startdate, enddate)

    # 下载归档（JSON + 资源）
    new_files = download_archives(startdate, enddate)

    # 收集涉及的年份
    years = sorted({d.strftime("%Y") for d in iter_dates(startdate, enddate)})

    # 按年份判断并重建汇总 JSON / MD
    for year in years:
        year_has_new = any(str(p.parent.name) == f"dsapi-json-{year}" for p in new_files)
        if need_rebuild(year, year_has_new):
            rebuild_year_json(year)
            rebuild_year_md(year)
        else:
            logger.info("%s 年无需重建汇总", year)

    logger.info("全部完成")


if __name__ == "__main__":
    main()
