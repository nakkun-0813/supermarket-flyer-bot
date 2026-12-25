import hashlib
import json
import os
import sys
from io import BytesIO

from PIL import Image, ImageDraw
from pydantic import BaseModel, Field

from common import (
    DEFAULT_DEVICE_SCALE_FACTOR,
    DEFAULT_USER_AGENT,
    DEFAULT_VIEWPORT,
    MAX_AUTO_DETECT_PAGES,
    call_gemini_with_fallback,
    click_and_follow_popup,
    get_config_path,
    get_target_models,
    goto_with_fallback,
    next_store_id,
)

PREVIEW_DIR = "setup_previews"


class FlyerLayoutAnalysis(BaseModel):
    needs_initial_click: bool = Field(
        description=(
            "現在の画面が『小さなチラシサムネイルの一覧ページ（下に更新日などが並んでいる状態）』であり、"
            "まず最新のチラシ（通常は一番左または上の最新日付のチラシ）をクリックして拡大ビューアを開く必要がある場合は True。"
            "すでに大きなチラシ紙面（ビューア）が開いている場合は False。"
        )
    )
    initial_click_point: list[int] | None = Field(
        default=None,
        description=(
            "needs_initial_click が True の場合、クリックして開くべき最新チラシの中心座標 [y, x]（0〜1000の正規化座標）。"
            "False の場合は null。"
        ),
    )
    flyer_box: list[int] = Field(
        description=(
            "チラシ本体が描画されている領域のバウンディングボックス [ymin, xmin, ymax, xmax] "
            "（0〜1000の正規化座標）。Webサイトのヘッダー、ナビゲーション、他店広告、余白は除外し、"
            "チラシの紙面そのものだけを正確に囲むこと。"
        )
    )
    is_double_spread: bool = Field(
        description="チラシが見開き2ページ構成（横長で左右に1ページずつ並んでいる）なら True、縦長1ページなら False"
    )
    has_next_page: bool = Field(
        description="画面上に『次へ』『チラシをめくる』『裏面』などのページ送りボタンや矢印が存在すれば True"
    )
    next_page_point: list[int] | None = Field(
        default=None,
        description=(
            "次ページ（裏面）へ切り替えるボタン・矢印の中心座標 [y, x]（0〜1000の正規化座標）。"
            "他店のチラシリンクや広告バナーの座標は絶対に選ばないこと。存在しない場合は null。"
        ),
    )
    reasoning: str = Field(
        description="なぜこの領域・操作と判断したかの簡潔な説明"
    )


def load_config(config_path: str | None = None) -> dict:
    path = config_path or get_config_path()
    if os.path.exists(path):
        with open(path, "r", encoding="utf-8") as f:
            return json.load(f)
    return {"stores": []}


def save_config(data: dict, config_path: str | None = None) -> None:
    path = config_path or get_config_path()
    with open(path, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)


def norm_to_pixel_box(norm_box: list[int], width: int, height: int) -> dict:
    ymin, xmin, ymax, xmax = [max(0, min(1000, int(v))) for v in norm_box]
    if ymin > ymax:
        ymin, ymax = ymax, ymin
    if xmin > xmax:
        xmin, xmax = xmax, xmin
    x = int(xmin / 1000 * width)
    y = int(ymin / 1000 * height)
    w = max(50, int((xmax - xmin) / 1000 * width))
    h = max(50, int((ymax - ymin) / 1000 * height))
    return {"x": x, "y": y, "width": min(w, max(1, width - x)), "height": min(h, max(1, height - y))}


def draw_debug_overlay(full_img: Image.Image, clip: dict, next_pt: list[int] | None, save_path: str) -> None:
    overlay = full_img.copy().convert("RGB")
    draw = ImageDraw.Draw(overlay)
    x1, y1 = clip["x"], clip["y"]
    x2, y2 = x1 + clip["width"], y1 + clip["height"]
    for offset in range(6):
        draw.rectangle([x1 - offset, y1 - offset, x2 + offset, y2 + offset], outline=(255, 0, 0))
    if next_pt and len(next_pt) == 2:
        ny = int(next_pt[0] / 1000 * full_img.height)
        nx = int(next_pt[1] / 1000 * full_img.width)
        r = 18
        draw.ellipse([nx - r, ny - r, nx + r, ny + r], outline=(0, 100, 255), width=5)
    overlay.save(save_path, format="JPEG", quality=90)


def analyze_layout(
    client,
    models: list[str],
    full_jpeg_bytes: bytes,
    previous_result: dict | None = None,
    user_feedback: str | None = None,
    already_opened_viewer: bool = False,
) -> FlyerLayoutAnalysis:
    from google.genai import types

    base_prompt = (
        "このWebページのスクリーンショットから、スーパーの『特売チラシ』の取得方法を判定してください。\n"
        "【重要ルール】\n"
        "1. もし画面上に『小さなチラシのサムネイルカードが横に複数並んでいる（下に〇〇月〇〇日更新などと書かれている）』状態であれば、"
        "それは一覧画面です。needs_initial_click=True とし、一番新しいチラシ（通常は一番左のカード）の中心座標を initial_click_point に指定してください。\n"
        "2. すでに大きなチラシ本体（ビューア）が表示されている場合は needs_initial_click=False とし、"
        "サイト上部のヘッダー、店舗名タイトル、右サイドバーの他店広告を除外して、チラシ紙面だけを flyer_box で囲んでください。\n"
        "3. next_page_point は『チラシをめくる』『次へ』『＞』など、現在のチラシを裏面へ切り替えるUIボタンの中心座標のみを指定してください。"
    )

    if already_opened_viewer:
        base_prompt += (
            "\n※すでにサムネイルをクリックしてチラシ詳細ビューアを開いた後の画面です。"
            "needs_initial_click は必ず False にして、大きく表示されているチラシ本体を flyer_box で囲んでください。"
        )

    if previous_result and user_feedback:
        base_prompt += (
            f"\n\n【前回推論結果の修正依頼】\n"
            f"前回の推論結果: {json.dumps(previous_result, ensure_ascii=False)}\n"
            f"ユーザーからの修正指示: 「{user_feedback}」\n"
            f"上記の修正指示を反映して、座標や設定を再計算してください。"
        )

    part = types.Part.from_bytes(data=full_jpeg_bytes, mime_type="image/jpeg")
    return call_gemini_with_fallback(
        client=client,
        models=models,
        contents=[part, base_prompt],
        response_schema=FlyerLayoutAnalysis,
        label="レイアウト解析",
    )


def get_ai_jpeg(page) -> tuple[Image.Image, bytes]:
    full_png = page.screenshot(scale="css")
    full_img = Image.open(BytesIO(full_png))
    ai_img = full_img.convert("RGB").resize(
        (1000, int(1000 * full_img.height / full_img.width)),
        Image.Resampling.LANCZOS,
    )
    buf = BytesIO()
    ai_img.save(buf, format="JPEG", quality=80)
    return full_img, buf.getvalue()


def _close_extra_pages(context, main_page) -> None:
    for p in list(getattr(context, "pages", [])):
        if p is not main_page:
            try:
                p.close()
            except Exception:
                pass


def _select_action(config: dict) -> tuple[str, int | None]:
    """登録済み店舗がある場合に、新規登録・再設定・削除を選択させます。"""
    stores = config.get("stores", [])
    if not stores:
        return "add", None

    print("\n現在登録されている店舗:")
    for idx, store in enumerate(stores, 1):
        print(f"  [{idx}] {store.get('name')} (id={store.get('id')}) - {store.get('url')}")

    print("\n操作を選択してください:")
    print("  1: 新規店舗を登録 (デフォルト)")
    print("  2: 既存店舗を再設定（上書き）")
    print("  3: 既存店舗を削除")
    choice = input("選択 [1/2/3]: ").strip() or "1"

    if choice == "1":
        return "add", None
    if choice in ("2", "3"):
        raw_idx = input("対象の番号を入力してください: ").strip()
        if not raw_idx.isdigit() or not (1 <= int(raw_idx) <= len(stores)):
            print("無効な番号です。")
            return "cancel", None
        return ("update" if choice == "2" else "delete"), int(raw_idx) - 1

    print("無効な選択です。")
    return "cancel", None


def main() -> int:
    config_path = get_config_path()
    config = load_config(config_path)
    print(f"保存先設定ファイル: {config_path}")

    action, target_idx = _select_action(config)
    if action == "cancel":
        return 1

    if action == "delete" and target_idx is not None:
        removed = config["stores"].pop(target_idx)
        save_config(config, config_path)
        print(f"削除完了: {removed.get('name')} (id={removed.get('id')}) を削除しました。")
        return 0

    if not os.environ.get("GEMINI_API_KEY"):
        print("エラー: 環境変数 GEMINI_API_KEY が設定されていません。")
        return 1

    default_name = ""
    default_url = ""
    existing_id = None
    if action == "update" and target_idx is not None:
        target_store = config["stores"][target_idx]
        default_name = target_store.get("name", "")
        default_url = target_store.get("url", "")
        existing_id = target_store.get("id")
        print(f"\n再設定対象: {default_name} ({default_url})")

    name_prompt = (
        f"1. 登録する店舗名を入力してください [Enterで '{default_name}' を維持]: "
        if default_name
        else "1. 登録する店舗名を入力してください（例: ダイエー池田駅前店）: "
    )
    url_prompt = (
        f"2. ターゲットとするスーパーのチラシURLを入力してください [Enterで既存URLを維持]: "
        if default_url
        else "2. ターゲットとするスーパーのチラシURLを入力してください: "
    )
    store_name = input(name_prompt).strip() or default_name
    store_url = input(url_prompt).strip() or default_url
    if not store_name or not store_url:
        print("店舗名とURLは必須です。")
        return 1

    from google import genai
    from google.genai import types
    from playwright.sync_api import sync_playwright

    os.makedirs(PREVIEW_DIR, exist_ok=True)
    client = genai.Client(http_options=types.HttpOptions(timeout=120000))
    models = get_target_models(client)
    print(f"使用モデル候補: {', '.join(models)}")

    viewport_w = DEFAULT_VIEWPORT["width"]
    viewport_h = DEFAULT_VIEWPORT["height"]

    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        context = browser.new_context(
            viewport={"width": viewport_w, "height": viewport_h},
            device_scale_factor=DEFAULT_DEVICE_SCALE_FACTOR,
            user_agent=DEFAULT_USER_AGENT,
        )
        page = context.new_page()
        active_page = page

        print(f"\nページを読み込んでいます: {store_url} ...")
        goto_with_fallback(page, store_url)
        full_img, full_jpeg = get_ai_jpeg(active_page)

        prev_dict = None
        feedback = None
        attempt = 1
        initial_click_xy = None

        while True:
            print(f"\n[AI解析 第{attempt}回] チラシ位置を推論しています...")
            analysis = analyze_layout(
                client,
                models,
                full_jpeg,
                prev_dict,
                feedback,
                already_opened_viewer=(initial_click_xy is not None),
            )

            # 一覧ページと判定された場合は、まずサムネイルをクリックして詳細ビューアを開く
            if (
                analysis.needs_initial_click
                and analysis.initial_click_point
                and len(analysis.initial_click_point) == 2
                and initial_click_xy is None
            ):
                iy = int(analysis.initial_click_point[0] / 1000 * viewport_h)
                ix = int(analysis.initial_click_point[1] / 1000 * viewport_w)
                initial_click_xy = {"x": ix, "y": iy}
                print(f"  [一覧ページ検出] 最新のチラシサムネイル ({ix}, {iy}) をクリックして拡大画面を開きます...")
                active_page = click_and_follow_popup(context, page, x=ix, y=iy, wait_ms=4500)
                full_img, full_jpeg = get_ai_jpeg(active_page)
                analysis = analyze_layout(client, models, full_jpeg, None, None, already_opened_viewer=True)

            clip = norm_to_pixel_box(analysis.flyer_box, viewport_w, viewport_h)

            overlay_path = os.path.join(PREVIEW_DIR, f"preview_overlay_{attempt}.jpg")
            crop_front_path = os.path.join(PREVIEW_DIR, f"preview_crop_front_{attempt}.jpg")

            draw_debug_overlay(full_img, clip, analysis.next_page_point, overlay_path)

            front_bytes = active_page.screenshot(clip=clip)
            with open(crop_front_path, "wb") as f:
                f.write(front_bytes)

            seen_hashes = {hashlib.md5(front_bytes).hexdigest()}
            captured_extra_paths: list[str] = []
            next_click_xy = None

            if analysis.has_next_page and analysis.next_page_point and len(analysis.next_page_point) == 2:
                ny = int(analysis.next_page_point[0] / 1000 * viewport_h)
                nx = int(analysis.next_page_point[1] / 1000 * viewport_w)
                next_click_xy = {"x": nx, "y": ny}

                test_page = active_page
                for page_idx in range(2, MAX_AUTO_DETECT_PAGES + 1):
                    test_page = click_and_follow_popup(context, test_page, x=nx, y=ny, wait_ms=3500)
                    page_bytes = test_page.screenshot(clip=clip)
                    page_hash = hashlib.md5(page_bytes).hexdigest()
                    if page_hash in seen_hashes:
                        break
                    seen_hashes.add(page_hash)
                    suffix = "back" if page_idx == 2 else f"p{page_idx}"
                    extra_path = os.path.join(PREVIEW_DIR, f"preview_crop_{suffix}_{attempt}.jpg")
                    with open(extra_path, "wb") as f:
                        f.write(page_bytes)
                    captured_extra_paths.append(extra_path)

                # 次回再試行に備えて初期状態へ戻す（スクロール位置も含めて初期化）
                _close_extra_pages(context, page)
                goto_with_fallback(page, store_url, settle_ms=3000)
                active_page = page
                if initial_click_xy:
                    active_page = click_and_follow_popup(
                        context,
                        page,
                        x=initial_click_xy["x"],
                        y=initial_click_xy["y"],
                        wait_ms=4000,
                    )

            detected_pages = 1 + len(captured_extra_paths)

            print("\n--- AIの認識結果 ---")
            print(f"判断理由: {analysis.reasoning}")
            print(f"事前クリック（一覧→詳細）: {initial_click_xy if initial_click_xy else 'なし'}")
            print(f"切り抜き座標: {clip}")
            print(f"見開き左右分割: {'あり' if analysis.is_double_spread else 'なし'}")
            print(f"検出ページ数: {detected_pages} ページ")
            print("\n以下の画像を確認してください:")
            print(f"  1. 全体枠確認（赤枠=チラシ領域 / 青丸=次へボタン）: {overlay_path}")
            print(f"  2. 実際の切り抜き画像（1ページ目・表面）: {crop_front_path}")
            for i, p_path in enumerate(captured_extra_paths, 2):
                print(f"  {i + 1}. 実際の切り抜き画像（{i}ページ目）: {p_path}")

            ans = input(
                "\nこの位置でチラシを読み込んでよろしいですか？ "
                "(y = 確定保存 / reset = 初期画面からやり直し / 修正指示を入力 = 再検討): "
            ).strip()

            if ans.lower() in ["y", "yes", "ok", "はい"]:
                config = load_config(config_path)
                store_id = existing_id or next_store_id(config["stores"])
                entry = {
                    "id": store_id,
                    "name": store_name,
                    "url": store_url,
                    "viewport": {"width": viewport_w, "height": viewport_h},
                    "initial_click": initial_click_xy,
                    "clip_area": clip,
                    "is_double_spread": analysis.is_double_spread,
                    "next_page_click": next_click_xy if captured_extra_paths else None,
                    "max_pages": detected_pages,
                }
                if action == "update" and target_idx is not None and target_idx < len(config["stores"]):
                    config["stores"][target_idx] = entry
                    action_label = "更新"
                else:
                    config["stores"].append(entry)
                    action_label = "登録"
                save_config(config, config_path)
                print(f"\n保存完了！ '{config_path}' に {store_name} (id={store_id}) を{action_label}しました。")
                break
            elif ans.lower() in ["reset", "r", "リセット"]:
                print("  [リセット] 初期ページを再読み込みして最初から解析し直します...")
                _close_extra_pages(context, page)
                goto_with_fallback(page, store_url)
                active_page = page
                full_img, full_jpeg = get_ai_jpeg(active_page)
                initial_click_xy = None
                prev_dict = None
                feedback = None
                attempt += 1
            else:
                prev_dict = analysis.model_dump()
                feedback = (
                    ans
                    if ans
                    else "枠の位置がずれています。チラシの紙面全体が過不足なく収まるように調整してください。"
                )
                attempt += 1

        browser.close()

    return 0


if __name__ == "__main__":
    sys.exit(main())