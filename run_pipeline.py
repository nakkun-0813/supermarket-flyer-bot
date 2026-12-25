import argparse
import hashlib
import json
import os
import re
import sys
import time
import unicodedata
from datetime import date
from io import BytesIO
from typing import Literal

from PIL import Image
from pydantic import BaseModel, Field

from common import (
    DEFAULT_DEVICE_SCALE_FACTOR,
    DEFAULT_USER_AGENT,
    DEFAULT_VIEWPORT,
    call_gemini_with_fallback,
    click_and_follow_popup,
    get_config_path,
    get_target_models,
    goto_with_fallback,
)
from date_utils import format_today_jst, get_today_jst, is_valid_for_today
from notifier import send_notifications
from preferences import EXTRACTION_PREFERENCES

DEBUG_DIR = "debug_images"


class FlyerItem(BaseModel):
    box_position: str = Field(
        description="その商品が配置されている枠の位置と枠線の特徴（例: '右下の青枠内', '中央の特集枠'）。"
    )
    box_date_label: str = Field(
        description="その商品を囲んでいる枠の日付見出しをそのまま正確に転記（例: '11/18', '11/17〜20', '毎日この価格'）。"
    )
    box_date_type: Literal["TODAY_ONLY", "PERIOD_VALID", "OTHER_DATE"] = Field(
        description=(
            "その枠が本日単日の枠なら 'TODAY_ONLY'、"
            "本日を含む複数日通し期間や常時特売枠なら 'PERIOD_VALID'、"
            "本日以外の単日枠（過去日・未来日）なら 'OTHER_DATE'。"
        )
    )
    name: str = Field(
        description="商品名と単位（例: '赤たまご 10個入', 'きゅうり 1本'）。同じ商品区画内の文字のみを読むこと。"
    )
    price_without_tax: int | None = Field(
        default=None,
        description="税抜価格（整数）。記載がない・読み取れない場合は null",
    )
    price_with_tax: int | None = Field(
        default=None,
        description="税込価格（整数）。記載がない・読み取れない場合は null",
    )
    condition: str | None = Field(
        default=None,
        description="お一人様1点限り、3割引などの条件（なければ null）",
    )


class FlyerExtractionResult(BaseModel):
    items: list[FlyerItem]


def to_optimized_jpeg_part(img: Image.Image, save_name: str, max_width: int = 2400):
    from google.genai import types

    os.makedirs(DEBUG_DIR, exist_ok=True)
    if img.mode != "RGB":
        img = img.convert("RGB")
    if img.width > max_width:
        ratio = max_width / img.width
        img = img.resize((max_width, int(img.height * ratio)), Image.Resampling.LANCZOS)

    save_path = os.path.join(DEBUG_DIR, f"{save_name}.jpg")
    img.save(save_path, format="JPEG", quality=95, subsampling=0, optimize=True)

    with open(save_path, "rb") as f:
        jpeg_bytes = f.read()

    print(f"    -> 画像保存: {save_path} ({img.width}x{img.height}px, {len(jpeg_bytes) // 1024} KB)", flush=True)
    return types.Part.from_bytes(data=jpeg_bytes, mime_type="image/jpeg")


def split_spread_image(raw_bytes: bytes, base_name: str) -> list:
    img = Image.open(BytesIO(raw_bytes))
    w, h = img.size
    mid = w // 2
    overlap = int(w * 0.03)
    left_img = img.crop((0, 0, mid + overlap, h))
    right_img = img.crop((mid - overlap, 0, w, h))
    return [
        to_optimized_jpeg_part(left_img, f"{base_name}_L"),
        to_optimized_jpeg_part(right_img, f"{base_name}_R"),
    ]


def _take_flyer_screenshot(page, clip: dict | None, clip_selector: str | None = None) -> bytes:
    """セレクタ指定があればその要素、なければ clip_area でスクリーンショットを撮影します。"""
    if clip_selector:
        try:
            locator = page.locator(clip_selector).first
            if locator.is_visible(timeout=3000):
                return locator.screenshot()
        except Exception as e:
            print(f"  [clip_selector 取得失敗のため clip_area にフォールバック] {clip_selector}: {str(e)[:120]}", flush=True)

    if clip:
        return page.screenshot(clip=clip)
    return page.screenshot()


def _dismiss_popups(page, selectors: list[str] | None) -> None:
    """店舗設定にポップアップ閉じ用セレクタがある場合、表示中であれば閉じます。"""
    if not selectors:
        return
    for selector in selectors:
        try:
            loc = page.locator(selector).first
            if loc.is_visible(timeout=2000):
                loc.click(timeout=3000)
                page.wait_for_timeout(800)
        except Exception:
            pass


def _close_extra_pages(context, main_page) -> None:
    """別タブで開いたポップアップページを後始末します。"""
    for p in list(getattr(context, "pages", [])):
        if p is not main_page:
            try:
                p.close()
            except Exception:
                pass


def capture_store_flyer(context, page, store: dict) -> tuple[list, str | None]:
    """
    指定店舗のチラシ画像を取得します。
    initial_click（一覧→詳細遷移）、新規タブ遷移、複数ページ（max_pages まで）に対応します。
    """
    parts = []
    name = store["name"]
    store_id = store.get("id", "store")
    url = store["url"]
    clip = store.get("clip_area")
    clip_selector = store.get("clip_selector")
    is_spread = store.get("is_double_spread", False)
    initial_click = store.get("initial_click")
    initial_click_selector = store.get("initial_click_selector")
    next_click = store.get("next_page_click")
    next_click_selector = store.get("next_page_selector")
    dismiss_selectors = store.get("dismiss_selectors")
    max_pages = max(1, int(store.get("max_pages", 2)))

    print(f"[{name}] 読み込み中: {url}", flush=True)
    active_page = page
    try:
        goto_with_fallback(page, url)
        _dismiss_popups(page, dismiss_selectors)

        # 一覧ページ型の場合は最新チラシサムネイルをクリックして詳細ビューアを開く
        if initial_click_selector or (initial_click and "x" in initial_click and "y" in initial_click):
            ix = initial_click.get("x") if initial_click else None
            iy = initial_click.get("y") if initial_click else None
            print(f"  [{name}] 事前クリックを実行 ({initial_click_selector or f'{ix}, {iy}'})", flush=True)
            active_page = click_and_follow_popup(
                context,
                page,
                x=ix,
                y=iy,
                selector=initial_click_selector,
                wait_ms=4500,
            )
            _dismiss_popups(active_page, dismiss_selectors)

        front_bytes = _take_flyer_screenshot(active_page, clip, clip_selector)
        seen_hashes = {hashlib.md5(front_bytes).hexdigest()}

        if is_spread:
            parts.extend(split_spread_image(front_bytes, f"{store_id}_front"))
        else:
            parts.append(to_optimized_jpeg_part(Image.open(BytesIO(front_bytes)), f"{store_id}_front"))

        has_next_trigger = bool(next_click_selector) or bool(
            next_click and "x" in next_click and "y" in next_click
        )
        if has_next_trigger and max_pages > 1:
            nx = next_click.get("x") if next_click else None
            ny = next_click.get("y") if next_click else None
            for page_idx in range(2, max_pages + 1):
                active_page = click_and_follow_popup(
                    context,
                    active_page,
                    x=nx,
                    y=ny,
                    selector=next_click_selector,
                    wait_ms=3500,
                )
                page_bytes = _take_flyer_screenshot(active_page, clip, clip_selector)
                page_hash = hashlib.md5(page_bytes).hexdigest()
                if page_hash in seen_hashes:
                    break
                seen_hashes.add(page_hash)

                suffix = "back" if page_idx == 2 else f"p{page_idx}"
                print(f"  [{name}] {page_idx}ページ目を検出しました", flush=True)
                if is_spread:
                    parts.extend(split_spread_image(page_bytes, f"{store_id}_{suffix}"))
                else:
                    parts.append(to_optimized_jpeg_part(Image.open(BytesIO(page_bytes)), f"{store_id}_{suffix}"))

        return parts, None
    except Exception as e:
        err_msg = str(e)
        print(f"  [キャプチャエラー] {name}: {err_msg}", flush=True)
        return parts, err_msg
    finally:
        _close_extra_pages(context, page)


def _normalize_item_name(name: str) -> str:
    normalized = unicodedata.normalize("NFKC", str(name)).lower()
    return re.sub(r"[\s・/()（）【】\[\]「」『』]+", "", normalized)


def _prices_compatible(a: dict, b: dict) -> bool:
    p1_no, p1_in = a.get("price_without_tax"), a.get("price_with_tax")
    p2_no, p2_in = b.get("price_without_tax"), b.get("price_with_tax")

    if p1_no is not None and p2_no is not None and p1_no != p2_no:
        return False
    if p1_in is not None and p2_in is not None and p1_in != p2_in:
        return False
    return True


def _merge_items(existing: dict, candidate: dict) -> dict:
    merged = dict(existing)
    if merged.get("box_date_type") != "TODAY_ONLY" and candidate.get("box_date_type") == "TODAY_ONLY":
        merged["box_date_type"] = "TODAY_ONLY"
        if candidate.get("box_date_label"):
            merged["box_date_label"] = candidate["box_date_label"]
    if merged.get("price_without_tax") is None and candidate.get("price_without_tax") is not None:
        merged["price_without_tax"] = candidate["price_without_tax"]
    if merged.get("price_with_tax") is None and candidate.get("price_with_tax") is not None:
        merged["price_with_tax"] = candidate["price_with_tax"]
    if not merged.get("condition") and candidate.get("condition"):
        merged["condition"] = candidate["condition"]
    return merged


def deduplicate_items(items: list[dict]) -> list[dict]:
    """見開き画像のオーバーラップ領域などから重複抽出された商品を統合します。"""
    deduped: list[dict] = []
    for item in items:
        norm_name = _normalize_item_name(item.get("name", ""))
        matched_idx = None
        if norm_name:
            for idx, existing in enumerate(deduped):
                if _normalize_item_name(existing.get("name", "")) == norm_name and _prices_compatible(existing, item):
                    matched_idx = idx
                    break
        if matched_idx is not None:
            deduped[matched_idx] = _merge_items(deduped[matched_idx], item)
        else:
            deduped.append(dict(item))
    return deduped


def build_extraction_prompt(store_name: str, today_str: str | None = None) -> str:
    t_str = today_str or format_today_jst()
    prefs = EXTRACTION_PREFERENCES
    max_items = prefs.get("max_items_per_store", 8)
    priority_str = "、".join(prefs.get("priority_categories", [])) or "指定なし"
    exclude_str = "、".join(prefs.get("exclude_categories", [])) or "なし"
    custom_inst = prefs.get("custom_instruction", "")

    return (
        f"これらは「{store_name}」のスーパー特売チラシ画像です。本日の日付は「{t_str}」です。\n\n"
        "【最重要ルール：枠線（ボックス）の境界を絶対に見誤らないこと】\n"
        "1. 日別に枠線で区切られている場合、必ずその商品を直接囲んでいる枠線の見出し日付を `box_date_label` に記入してください。\n"
        f"2. 無理に品数を増やすために、隣の枠（過去日や未来日の枠）にある商品を「{t_str}」だと偽って出力することは厳禁です。\n"
        f"3. 優先順位として、まず本日「{t_str}」の単日枠内の商品を抽出し、次に期間通し（{t_str}を含む期間）や常時特売枠の商品を追加してください。\n"
        "4. 1つの商品区画（商品写真・商品名・価格がセットになっている最小単位）の中で、商品名と価格を1対1で正確にペアリングしてください。\n"
        "5. 見開きを左右分割した画像で同じ商品が重複して写っている場合は、1件にまとめて出力してください。\n\n"
        "【ユーザーの抽出好み設定】\n"
        f"- 抽出目安品数: 最大 {max_items} 品程度（本日有効な目玉商品を優先）\n"
        f"- 優先カテゴリ: {priority_str}\n"
        f"- 除外カテゴリ: {exclude_str}\n"
        f"- 追加方針: {custom_inst}"
    )


def extract_deals(
    client,
    models: list[str],
    store_name: str,
    image_parts: list,
    today: date | None = None,
) -> tuple[list[dict], str | None]:
    if not image_parts:
        return [], "チラシ画像が取得できませんでした"

    target_today = today or get_today_jst()
    today_str = format_today_jst(target_today)
    prompt = build_extraction_prompt(store_name, today_str)
    max_items = EXTRACTION_PREFERENCES.get("max_items_per_store", 8)

    try:
        result = call_gemini_with_fallback(
            client=client,
            models=models,
            contents=[*image_parts, prompt],
            response_schema=FlyerExtractionResult,
            label=f"{store_name} 画像{len(image_parts)}枚",
        )
    except Exception as e:
        err_msg = str(e)
        print(f"  [解析失敗] {store_name}: {err_msg[:180]}", flush=True)
        return [], err_msg

    raw_items = [item.model_dump() for item in result.items]
    valid_items = [item for item in raw_items if is_valid_for_today(item, today=target_today)]
    deduped_items = deduplicate_items(valid_items)
    deduped_items.sort(key=lambda x: 0 if x.get("box_date_type") == "TODAY_ONLY" else 1)

    print(
        f"  [解析成功] {store_name}: 抽出{len(raw_items)}品 -> 当日有効 {len(valid_items)}品"
        f" -> 重複統合後 {len(deduped_items)}品",
        flush=True,
    )
    return deduped_items[:max_items], None


def format_item_line(item: dict) -> str:
    """特売商品1件を通知用の1行テキストへ整形します。"""
    name = item.get("name", "特売品")
    p_no_tax = item.get("price_without_tax")
    p_tax = item.get("price_with_tax")
    date_label = item.get("box_date_label")
    cond_val = item.get("condition")

    if p_no_tax is not None and p_tax is not None:
        price_str = f"税抜{p_no_tax}円 (税込{p_tax}円)"
    elif p_no_tax is not None:
        price_str = f"税抜{p_no_tax}円"
    elif p_tax is not None:
        price_str = f"税込{p_tax}円"
    else:
        price_str = "特価"

    notes = [x for x in [date_label, cond_val] if x and str(x).lower() != "null"]
    cond_str = f" ※{'・'.join(notes)}" if notes else ""
    return f"・{name}：{price_str}{cond_str}"


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="AI Supermarket Flyer Extraction & Notification Pipeline")
    parser.add_argument(
        "--dry-run",
        action="store_true",
        default=os.environ.get("DRY_RUN", "").lower() in ("1", "true", "yes"),
        help="通知を送信せず、抽出結果のプレビュー表示のみ行います",
    )
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    config_path = get_config_path()

    if not os.environ.get("GEMINI_API_KEY"):
        print("エラー: 環境変数 GEMINI_API_KEY が設定されていません。", flush=True)
        return 1

    if not os.path.exists(config_path):
        print(f"エラー: {config_path} が見つかりません。先に `python setup_store.py` を実行してください。", flush=True)
        return 1

    with open(config_path, "r", encoding="utf-8") as f:
        config = json.load(f)

    stores = config.get("stores", [])
    if not stores:
        print("エラー: 登録されている店舗がありません。先に `python setup_store.py` を実行して店舗を登録してください。", flush=True)
        return 1

    from google import genai
    from google.genai import types
    from playwright.sync_api import sync_playwright

    today = get_today_jst()
    today_str = format_today_jst(today)
    client = genai.Client(http_options=types.HttpOptions(timeout=90000))
    target_models = get_target_models(client)
    print(f"使用モデル候補: {', '.join(target_models)}", flush=True)

    message_blocks = [f"🛒 本日({today_str})のスーパー特売まとめ"]
    failed_stores = 0

    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        context = browser.new_context(
            viewport=DEFAULT_VIEWPORT,
            device_scale_factor=DEFAULT_DEVICE_SCALE_FACTOR,
            user_agent=DEFAULT_USER_AGENT,
        )
        page = context.new_page()

        for store in stores:
            vp = store.get("viewport", DEFAULT_VIEWPORT)
            page.set_viewport_size(vp)

            parts, capture_err = capture_store_flyer(context, page, store)
            items: list[dict] = []
            extract_err: str | None = None
            if parts:
                items, extract_err = extract_deals(client, target_models, store["name"], parts, today=today)

            block = [f"■ {store['name']}"]
            if items:
                for item in items:
                    block.append(format_item_line(item))
            elif capture_err or extract_err:
                failed_stores += 1
                block.append("・本日のチラシ情報の取得に失敗しました")
            else:
                block.append("・本日有効な特売商品は見つかりませんでした")

            block.append(f"🔗 {store['url']}")
            message_blocks.append("\n".join(block))
            time.sleep(2)

        browser.close()

    final_text = "\n\n".join(message_blocks)
    print("\n--- 送信メッセージプレビュー ---", flush=True)
    print(final_text, flush=True)

    if args.dry_run:
        print("\n[DRY RUN] 通知送信をスキップしました。", flush=True)
        return 1 if failed_stores == len(stores) else 0

    notify_result = send_notifications(final_text)

    if not notify_result["configured"]:
        print("エラー: 通知先が1つも設定されていないため異常終了します。", flush=True)
        return 1

    if notify_result["failed"]:
        print(f"エラー: 一部の通知先への配信に失敗しました: {', '.join(notify_result['failed'])}", flush=True)
        return 1

    if failed_stores == len(stores):
        print("エラー: すべての店舗でチラシ取得/解析に失敗しました。", flush=True)
        return 1

    return 0


if __name__ == "__main__":
    sys.exit(main())
