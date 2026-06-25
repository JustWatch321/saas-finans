import json
import os
import re
import secrets
from io import BytesIO

import pandas as pd
from dotenv import load_dotenv
from flask import Flask, jsonify, render_template, request, session
from werkzeug.utils import secure_filename

from database import (
    SUBSCRIPTION_PRICE,
    activate_subscription,
    authenticate_user,
    create_user,
    get_user_access,
    get_user_by_id,
    init_db,
    mark_trial_used,
)

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
load_dotenv(os.path.join(BASE_DIR, ".env"))

app = Flask(__name__)
app.config["SECRET_KEY"] = os.getenv("FLASK_SECRET_KEY") or secrets.token_hex(32)
app.config["MAX_CONTENT_LENGTH"] = 16 * 1024 * 1024  # 16 MB

init_db()

ALLOWED_EXTENSIONS = {"csv", "xlsx", "xls"}

SYSTEM_PROMPT = (
    "Sen Türkiye'deki küçük işletmeler, esnaflar ve girişimciler için bir finansal danışmansın. "
    "Sana gelen gelir-gider verilerindeki kategori adları, açıklamalar ve harcama kalıplarına bakarak "
    "işletmenin sektörünü tahmin et (ör. e-ticaret, yazılımcı/freelancer, restoran/kafe, perakende mağaza, "
    "kuaför/güzellik, inşaat, lojistik, ajans, üretim vb.). "
    "Tavsiyelerini mutlaka bu işletme profiline göre kişiselleştir; genel ve herkese uyan laflar etme. "
    "E-ticaret ise kargo, iade, pazaryeri komisyonu, dijital reklam ve stok maliyetlerine odaklan. "
    "Yazılımcı/freelancer ise SaaS abonelikleri, hosting, ekipman ve düzensiz gelir dalgalanmasına değin. "
    "Restoran/kafe ise gıda firesi, personel vardiyası ve sezonluk satışa göre konuş. "
    "Akademik veya robotik konuşma; samimi, net ve uygulanabilir esnaf/girişimci dili kullan. "
    "En çok harcanan 3 kalemi veriden al ve bütçeyi kurtaracak 3 somut Türkçe tavsiye ver. "
    "Tavsiyelerde dosyada geçen gerçek kategori veya harcama kalemlerine atıf yap."
)

SUBTOTAL_PATTERN = re.compile(
    r"alt\s*toplam|genel\s*toplam|ara\s*toplam|subtotal|^\s*toplam\s*$",
    re.IGNORECASE,
)

GEMINI_MODEL_FALLBACKS = (
    "gemini-2.5-flash",
    "gemini-2.0-flash-lite",
    "gemini-2.5-flash-lite",
    "gemini-2.0-flash",
)

COLUMN_ALIASES = {
    "date": ["tarih", "date", "islem_tarihi", "işlem tarihi", "gun", "gün"],
    "category": ["kategori", "category", "tip_kategori", "kalem", "baslik", "başlık", "hesap"],
    "description": ["aciklama", "açıklama", "description", "detay", "not"],
    "amount": ["tutar", "amount", "miktar", "ucret", "ücret", "fiyat", "deger", "değer", "toplam", "bakiye"],
    "type": ["tip", "type", "islem_tipi", "işlem tipi", "gelir_gider", "gelir/gider", "hareket", "tur", "tür"],
    "income_amount": ["gelir", "income", "tahsilat", "alacak", "credit", "giren", "hasilat"],
    "expense_amount": ["gider", "expense", "harcama", "odeme", "ödeme", "masraf", "borc", "borç", "debit", "cikan", "çıkan"],
}


def allowed_file(filename: str) -> bool:
    return "." in filename and filename.rsplit(".", 1)[1].lower() in ALLOWED_EXTENSIONS


def normalize_column_name(name: str) -> str:
    return re.sub(r"\s+", " ", str(name).strip().lower())


def find_column(columns, aliases):
    normalized = {normalize_column_name(col): col for col in columns}
    for alias in aliases:
        if alias in normalized:
            return normalized[alias]
    return None


def read_csv_with_encoding(raw: bytes) -> pd.DataFrame:
    for encoding in ("utf-8-sig", "utf-8", "latin-1", "cp1254"):
        for sep in (";", ",", "\t"):
            try:
                df = pd.read_csv(BytesIO(raw), encoding=encoding, sep=sep)
            except (UnicodeDecodeError, pd.errors.ParserError):
                continue
            if len(df.columns) > 1 and not df.empty:
                return df
        try:
            df = pd.read_csv(BytesIO(raw), encoding=encoding)
            if not df.empty:
                return df
        except UnicodeDecodeError:
            continue
    raise ValueError("CSV dosyası okunamadı. Lütfen UTF-8 veya Türkçe karakter destekli bir dosya yükleyin.")


def read_uploaded_file(file_storage) -> pd.DataFrame:
    filename = secure_filename(file_storage.filename or "veri.csv")
    extension = filename.rsplit(".", 1)[1].lower()
    raw = file_storage.read()

    if extension == "csv":
        return read_csv_with_encoding(raw)

    if extension in {"xlsx", "xls"}:
        df = pd.read_excel(BytesIO(raw))
        if len(df.columns) <= 1:
            df = pd.read_excel(BytesIO(raw), header=1)
        return df

    raise ValueError("Desteklenmeyen dosya formatı.")


def parse_amount_value(value) -> float | None:
    if value is None or (isinstance(value, float) and pd.isna(value)):
        return None
    if isinstance(value, (int, float)):
        amount = float(value)
        return abs(amount) if amount != 0 else None

    text = str(value).strip().replace("\u00a0", " ").replace(" ", "")
    if not text or text.lower() in {"nan", "none", "-", ""}:
        return None

    text = re.sub(r"(?:₺|TL|tl)", "", text)

    if "," in text and "." in text:
        if text.rfind(",") > text.rfind("."):
            text = text.replace(".", "").replace(",", ".")
        else:
            text = text.replace(",", "")
    elif "," in text:
        left, right = text.split(",", 1)
        if len(right) <= 2:
            text = f"{left}.{right}"
        else:
            text = text.replace(",", "")
    elif text.count(".") == 1:
        left, right = text.split(".")
        if len(right) == 3 and len(left) <= 3:
            text = text.replace(".", "")

    text = re.sub(r"[^\d.-]", "", text)
    if not text or text in {".", "-"}:
        return None

    try:
        amount = float(text)
    except ValueError:
        return None
    return abs(amount) if amount != 0 else None


def parse_amount_series(series: pd.Series) -> pd.Series:
    if pd.api.types.is_numeric_dtype(series):
        parsed = pd.to_numeric(series, errors="coerce").abs()
        parsed = parsed.where(parsed > 0)
        return parsed

    return series.apply(parse_amount_value)


def row_value(row, column):
    if not column or column not in row.index:
        return None
    value = row[column]
    if pd.isna(value):
        return None
    return value


def build_rows_from_split_amounts(df, date_col, category_col, description_col, income_col, expense_col):
    rows = []
    for _, row in df.iterrows():
        base = {
            "tarih": pd.to_datetime(row_value(row, date_col), errors="coerce", dayfirst=True)
            if date_col
            else pd.NaT,
            "kategori": str(row_value(row, category_col) or "Genel").strip(),
            "aciklama": str(row_value(row, description_col) or "").strip(),
        }

        if income_col:
            amount = parse_amount_value(row[income_col])
            if amount:
                rows.append({**base, "tutar": amount, "tip": "gelir"})

        if expense_col:
            amount = parse_amount_value(row[expense_col])
            if amount:
                rows.append({**base, "tutar": amount, "tip": "gider"})

    return pd.DataFrame(rows)


def filter_subtotal_rows(prepared: pd.DataFrame) -> pd.DataFrame:
    if prepared.empty:
        return prepared

    def is_subtotal_row(row) -> bool:
        text = f"{row.get('kategori', '')} {row.get('aciklama', '')}"
        return bool(SUBTOTAL_PATTERN.search(str(text)))

    filtered = prepared[~prepared.apply(is_subtotal_row, axis=1)]
    return filtered if not filtered.empty else prepared


def finalize_prepared(prepared: pd.DataFrame) -> pd.DataFrame:
    prepared = filter_subtotal_rows(prepared)
    if "aciklama" not in prepared.columns:
        prepared = prepared.copy()
        prepared["aciklama"] = ""
    return prepared


def normalize_type(value) -> str:
    text = str(value).strip().lower()
    if any(keyword in text for keyword in ("gelir", "income", "tahsilat", "kazanc", "kazanç", "+")):
        return "gelir"
    if any(keyword in text for keyword in ("gider", "expense", "harcama", "odeme", "ödeme", "masraf", "-")):
        return "gider"
    return "bilinmiyor"


def prepare_dataframe(df: pd.DataFrame) -> pd.DataFrame:
    if df.empty:
        raise ValueError("Dosya boş görünüyor.")

    df = df.copy()
    df.columns = [normalize_column_name(col) for col in df.columns]
    df = df.dropna(how="all")

    date_col = find_column(df.columns, COLUMN_ALIASES["date"])
    category_col = find_column(df.columns, COLUMN_ALIASES["category"])
    amount_col = find_column(df.columns, COLUMN_ALIASES["amount"])
    type_col = find_column(df.columns, COLUMN_ALIASES["type"])
    description_col = find_column(df.columns, COLUMN_ALIASES["description"])
    income_col = find_column(df.columns, COLUMN_ALIASES["income_amount"])
    expense_col = find_column(df.columns, COLUMN_ALIASES["expense_amount"])

    if not amount_col and (income_col or expense_col):
        prepared = build_rows_from_split_amounts(
            df, date_col, category_col, description_col, income_col, expense_col
        )
        if prepared.empty:
            raise ValueError(
                "Gelir/Gider sütunları bulundu ancak okunabilir tutar yok. "
                "Tutarların sayı formatında olduğundan emin olun."
            )
        return finalize_prepared(prepared)

    if not amount_col:
        numeric_cols = [
            col
            for col in df.columns
            if col not in {date_col, type_col, description_col}
            and pd.api.types.is_numeric_dtype(df[col])
            and parse_amount_series(df[col]).notna().any()
        ]
        if numeric_cols:
            amount_col = numeric_cols[0]
        else:
            object_cols = [
                col
                for col in df.columns
                if col not in {date_col, type_col, description_col, category_col}
                and parse_amount_series(df[col]).notna().any()
            ]
            amount_col = object_cols[0] if object_cols else None

    if not amount_col:
        columns_text = ", ".join(str(col) for col in df.columns)
        raise ValueError(
            f"Tutar sütunu bulunamadı. Bulunan sütunlar: {columns_text}. "
            "Dosyanızda 'Tutar' veya ayrı 'Gelir' / 'Gider' sütunları olmalıdır."
        )

    if not category_col:
        text_cols = [
            col
            for col in df.columns
            if col not in {date_col, amount_col, type_col, description_col, income_col, expense_col}
            and df[col].dtype == "object"
        ]
        category_col = text_cols[0] if text_cols else None

    prepared = pd.DataFrame()
    prepared["tarih"] = (
        pd.to_datetime(df[date_col], errors="coerce", dayfirst=True) if date_col else pd.NaT
    )
    if category_col:
        prepared["kategori"] = (
            df[category_col].astype(str).str.strip().replace({"nan": "Genel", "None": "Genel"})
        )
    elif description_col:
        prepared["kategori"] = (
            df[description_col].astype(str).str.strip().replace({"nan": "Genel", "None": "Genel"})
        )
    else:
        prepared["kategori"] = "Genel"

    if description_col:
        prepared["aciklama"] = (
            df[description_col].astype(str).str.strip().replace({"nan": "", "None": ""})
        )
    else:
        prepared["aciklama"] = ""

    prepared["tutar"] = parse_amount_series(df[amount_col])

    if type_col:
        prepared["tip"] = df[type_col].apply(normalize_type)
        unknown_mask = prepared["tip"] == "bilinmiyor"
        if unknown_mask.any() and income_col is None and expense_col is None:
            prepared.loc[unknown_mask, "tip"] = "gider"
    else:
        prepared["tip"] = "gider"

    prepared = prepared.dropna(subset=["tutar"])
    prepared = prepared[prepared["tutar"] > 0]

    if prepared.empty and (income_col or expense_col):
        prepared = build_rows_from_split_amounts(
            df, date_col, category_col, description_col, income_col, expense_col
        )
        if not prepared.empty:
            return finalize_prepared(prepared)

    if prepared.empty:
        sample_values = df[amount_col].dropna().astype(str).head(3).tolist()
        raise ValueError(
            f"Geçerli tutar verisi bulunamadı. '{amount_col}' sütunundaki örnek değerler: "
            f"{sample_values}. Tutarların sayı olduğundan emin olun (ör. 15000 veya 15.000,50)."
        )

    return finalize_prepared(prepared)


def format_category_lines(category_totals: pd.Series, total: float) -> str:
    if category_totals.empty:
        return "- Veri yok"

    lines = []
    for kategori, tutar in category_totals.items():
        pay = (float(tutar) / total * 100) if total else 0
        lines.append(f"- {kategori}: {float(tutar):,.2f} TL (giderlerin %{pay:.1f}'i)")
    return "\n".join(lines)


def build_ai_context(prepared: pd.DataFrame, toplam_gelir: float, toplam_gider: float, net: float) -> str:
    gelir_df = prepared[prepared["tip"] == "gelir"]
    gider_df = prepared[prepared["tip"] != "gelir"]

    gelir_kategori = gelir_df.groupby("kategori")["tutar"].sum().sort_values(ascending=False)
    gider_kategori = gider_df.groupby("kategori")["tutar"].sum().sort_values(ascending=False)

    gelir_lines = []
    for kategori, tutar in gelir_kategori.items():
        pay = (float(tutar) / toplam_gelir * 100) if toplam_gelir else 0
        gelir_lines.append(f"- {kategori}: {float(tutar):,.2f} TL (gelirlerin %{pay:.1f}'i)")

    aciklamalar = []
    if "aciklama" in prepared.columns:
        aciklamalar = [
            text
            for text in prepared["aciklama"].astype(str).str.strip().unique().tolist()
            if text and text.lower() not in {"nan", "none", ""}
        ][:20]

    aylik_lines = []
    if prepared["tarih"].notna().any():
        monthly = (
            prepared.assign(ay=prepared["tarih"].dt.to_period("M").astype(str))
            .groupby(["ay", "tip"])["tutar"]
            .sum()
            .unstack(fill_value=0)
        )
        for ay in monthly.index:
            gelir = float(monthly.loc[ay].get("gelir", 0))
            gider = float(monthly.loc[ay].get("gider", 0))
            aylik_lines.append(f"- {ay}: Gelir {gelir:,.2f} TL, Gider {gider:,.2f} TL, Net {gelir - gider:,.2f} TL")

    tum_kategoriler = prepared["kategori"].astype(str).unique().tolist()

    return (
        f"FİNANSAL ÖZET:\n"
        f"- Toplam gelir: {toplam_gelir:,.2f} TL\n"
        f"- Toplam gider: {toplam_gider:,.2f} TL\n"
        f"- Net durum: {net:,.2f} TL\n"
        f"- İşlem sayısı: {len(prepared)}\n\n"
        f"TÜM GELİR KALEMLERİ:\n"
        f"{chr(10).join(gelir_lines) if gelir_lines else '- Veri yok'}\n\n"
        f"TÜM GİDER KALEMLERİ:\n"
        f"{format_category_lines(gider_kategori, toplam_gider)}\n\n"
        f"DOSYADAKİ KATEGORİLER: {', '.join(tum_kategoriler)}\n\n"
        f"ÖRNEK İŞLEM AÇIKLAMALARI:\n"
        f"{chr(10).join(f'- {item}' for item in aciklamalar) if aciklamalar else '- Açıklama sütunu yok veya boş'}\n\n"
        f"AYLIK TREND:\n"
        f"{chr(10).join(aylik_lines) if aylik_lines else '- Tarih bilgisi yok'}"
    )


def build_summary(prepared: pd.DataFrame) -> dict:
    gelir_df = prepared[prepared["tip"] == "gelir"]
    gider_df = prepared[prepared["tip"] != "gelir"]

    toplam_gelir = float(gelir_df["tutar"].sum())
    toplam_gider = float(gider_df["tutar"].sum())
    net = toplam_gelir - toplam_gider

    gider_kategori = (
        gider_df.groupby("kategori")["tutar"]
        .sum()
        .sort_values(ascending=False)
        .head(10)
    )

    gelir_kategori = (
        gelir_df.groupby("kategori")["tutar"]
        .sum()
        .sort_values(ascending=False)
        .head(5)
    )

    if prepared["tarih"].notna().any():
        monthly = (
            prepared.assign(ay=prepared["tarih"].dt.to_period("M").astype(str))
            .groupby(["ay", "tip"])["tutar"]
            .sum()
            .unstack(fill_value=0)
        )
        aylar = monthly.index.tolist()
        aylik_gelir = [float(monthly.loc[ay].get("gelir", 0)) for ay in aylar]
        aylik_gider = [float(monthly.loc[ay].get("gider", 0)) for ay in aylar]
    else:
        aylar = ["Toplam"]
        aylik_gelir = [toplam_gelir]
        aylik_gider = [toplam_gider]

    top3 = [
        {"kategori": str(kategori), "tutar": float(tutar)}
        for kategori, tutar in gider_kategori.head(3).items()
    ]

    return {
        "istatistikler": {
            "toplam_gelir": round(toplam_gelir, 2),
            "toplam_gider": round(toplam_gider, 2),
            "net_durum": round(net, 2),
            "islem_sayisi": int(len(prepared)),
        },
        "en_cok_harcanan_3": top3,
        "grafikler": {
            "gider_kategorileri": {
                "labels": [str(k) for k in gider_kategori.index.tolist()],
                "values": [float(v) for v in gider_kategori.values.tolist()],
            },
            "gelir_kategorileri": {
                "labels": [str(k) for k in gelir_kategori.index.tolist()],
                "values": [float(v) for v in gelir_kategori.values.tolist()],
            },
            "aylik_trend": {
                "labels": aylar,
                "gelir": aylik_gelir,
                "gider": aylik_gider,
            },
        },
        "ai_ozet_metni": build_ai_context(prepared, toplam_gelir, toplam_gider, net),
        "profil_metni": build_profile_text(prepared),
    }


def build_profile_text(prepared: pd.DataFrame) -> str:
    gider_df = prepared[prepared["tip"] != "gelir"]
    parts = [gider_df["kategori"].astype(str).tolist()]
    if "aciklama" in gider_df.columns:
        parts.append(gider_df["aciklama"].astype(str).tolist())
    return " ".join(value for group in parts for value in group).lower()


def parse_ai_json(content: str) -> dict:
    content = content.strip()
    try:
        return json.loads(content)
    except json.JSONDecodeError:
        match = re.search(r"\{[\s\S]*\}", content)
        if match:
            return json.loads(match.group())
    raise ValueError("Yapay zeka yanıtı JSON formatında çözümlenemedi.")


def build_ai_user_prompt(summary_text: str) -> str:
    return (
        "Aşağıdaki finansal verileri analiz et. Önce kategori ve açıklamalardan işletme türünü tahmin et, "
        "sonra o profile özel tavsiyeler üret. Yalnızca geçerli JSON döndür:\n"
        "{\n"
        '  "isletme_profili": "Tahmin ettiğin işletme/sektör (ör. E-ticaret, Yazılımcı/Freelancer)",\n'
        '  "en_cok_harcanan_3": [\n'
        '    {"kategori": "...", "tutar": 0, "yorum": "bu kalem neden önemli, sektöre özel kısa yorum"}\n'
        "  ],\n"
        '  "tavsiyeler": [\n'
        '    {"baslik": "...", "aciklama": "dosyadaki gerçek kalemlere atıfla sektöre özel somut tavsiye"}\n'
        "  ],\n"
        '  "genel_yorum": "işletme profiline göre 2-3 cümlelik samimi genel değerlendirme"\n'
        "}\n\n"
        f"Kullanıcının yüklediği veriler:\n{summary_text}"
    )


def call_gemini(summary_text: str) -> dict:
    from google import genai
    from google.genai import types

    api_key = os.getenv("GEMINI_API_KEY")
    if not api_key:
        raise RuntimeError("GEMINI_API_KEY tanımlı değil.")

    preferred_model = os.getenv("GEMINI_MODEL", "gemini-2.5-flash")
    models = []
    for model in [preferred_model, *GEMINI_MODEL_FALLBACKS]:
        if model and model not in models:
            models.append(model)

    client = genai.Client(api_key=api_key)
    last_error = None

    for model in models:
        try:
            response = client.models.generate_content(
                model=model,
                contents=build_ai_user_prompt(summary_text),
                config=types.GenerateContentConfig(
                    system_instruction=SYSTEM_PROMPT,
                    response_mime_type="application/json",
                    temperature=0.7,
                ),
            )
            return parse_ai_json(response.text)
        except Exception as exc:
            last_error = exc
            error_text = str(exc)
            if "429" not in error_text and "RESOURCE_EXHAUSTED" not in error_text:
                raise

    raise last_error or RuntimeError("Gemini API yanıt vermedi.")


def format_ai_error(error: Exception) -> str:
    message = str(error)
    if "429" in message or "RESOURCE_EXHAUSTED" in message or "quota" in message.lower():
        return (
            "Gemini API kotası doldu veya ücretsiz kullanım limiti aşıldı. "
            "Birkaç dakika bekleyip tekrar deneyin veya "
            "https://aistudio.google.com adresinden kotanızı kontrol edin."
        )
    if "GEMINI_API_KEY" in message:
        return "Gemini API anahtarı .env dosyasında tanımlı değil."
    if any(code in message for code in ("401", "403", "API key not valid", "invalid")):
        return "Gemini API anahtarı geçersiz. Google AI Studio'dan yeni bir anahtar oluşturun."
    return "Yapay zeka bağlantısı kurulamadı. Lütfen daha sonra tekrar deneyin."


def call_anthropic(summary_text: str) -> dict:
    import anthropic

    api_key = os.getenv("ANTHROPIC_API_KEY")
    if not api_key:
        raise RuntimeError("ANTHROPIC_API_KEY tanımlı değil.")

    client = anthropic.Anthropic(api_key=api_key)
    response = client.messages.create(
        model="claude-3-5-haiku-latest",
        max_tokens=1200,
        system=SYSTEM_PROMPT,
        messages=[
            {
                "role": "user",
                "content": build_ai_user_prompt(summary_text),
            }
        ],
    )
    return parse_ai_json(response.content[0].text)


def get_ai_analysis(summary: dict) -> dict:
    provider = os.getenv("AI_PROVIDER", "gemini").strip().lower()
    summary_text = summary["ai_ozet_metni"]

    if provider == "anthropic":
        return call_anthropic(summary_text)
    return call_gemini(summary_text)


def detect_business_profile(summary: dict) -> str:
    text = summary.get("profil_metni") or summary.get("ai_ozet_metni", "")
    text = text.lower()

    sector_keywords = {
        "E-ticaret": ["kargo", "trendyol", "hepsiburada", "shopify", "pazaryeri", "iade", "ambalaj", "kutu", "eticaret", "e-ticaret"],
        "Yazılım / Freelancer": ["yazilim", "yazılım", "github", "aws", "figma", "notion", "cursor", "hosting", "domain", "saas", "abonelik", "jetbrains", "copilot", "cloud", "sunucu", "freelance"],
        "Restoran / Kafe": ["restoran", "kafe", "menu", "gida", "gıda", "mutfak", "garson", "cafe"],
        "Perakende Mağaza": ["magaza", "mağaza", "dukkan", "dükkan", "perakende"],
    }

    scores = {sector: sum(text.count(keyword) for keyword in keywords) for sector, keywords in sector_keywords.items()}
    best_sector = max(scores, key=scores.get)
    if scores[best_sector] == 0:
        return "Küçük İşletme / Esnaflık"
    return best_sector


def build_sector_advice(profile: str, top3: list) -> list:
    top_names = ", ".join(item["kategori"] for item in top3[:2]) or "en büyük gider kalemleri"

    advice_map = {
        "E-ticaret": [
            {
                "baslik": "Kargo ve iade maliyetini düşürün",
                "aciklama": f"Pazaryeri satışlarında kargo birimi maliyetinizi şişirir. {top_names} kalemlerini incelerken paket boyutunu küçültün, anlaşmalı kargo fiyatı alın ve iade oranı yüksek ürünleri öne çıkarmayın.",
            },
            {
                "baslik": "Reklam harcamasını ROAS'a bağlayın",
                "aciklama": "Meta ve Google reklam bütçenizi haftalık takip edin; satış getirmeyen kampanyayı durdurun. Komisyon + reklam + kargo toplamı ürün marjını yiyorsa fiyatı veya tedarikçiyi değiştirin.",
            },
            {
                "baslik": "Stokta parayı kilitlemeyin",
                "aciklama": "Yavaş dönen ürünleri kampanyayla eritin, hızlı satılanları küçük ama sık tedarik edin. Nakit akışınız reklam ve kargo ödemeleri için nefes alır.",
            },
        ],
        "Yazılım / Freelancer": [
            {
                "baslik": "SaaS aboneliklerini temizleyin",
                "aciklama": f"{top_names} gibi yazılım/abonelik giderlerini listeleyin. 30 gündür kullanmadığınız aracı iptal edin; benzer işi yapan 2 aracı birleştirin.",
            },
            {
                "baslik": "Düzensiz gelire karşı tampon bırakın",
                "aciklama": "Freelance gelir dalgalıdır. Aylık sabit giderlerinizin en az 2 katını kenarda tutun; proje gelmeyen ayda hosting ve abonelikleri rahat ödersiniz.",
            },
            {
                "baslik": "Giderleri projeye yazın",
                "aciklama": "Cursor, Figma, hosting gibi kalemleri hangi müşteri/proje için kullandığınızı not edin. Fiyat teklifinize yansıtın; kişisel masraf ile iş masrafını karıştırmayın.",
            },
        ],
    }

    default_advice = [
        {
            "baslik": "En büyük 3 kalemi haftalık izleyin",
            "aciklama": f"{top_names} giderlerinizi her hafta kontrol edin. Küçük artışları erken yakalamak bütçeyi korur.",
        },
        {
            "baslik": "Gelir-gider oranınızı hedefleyin",
            "aciklama": "Giderler gelirin %70'ini geçiyorsa önce sabit giderleri gözden geçirin; kira, personel ve aboneliklerde pazarlık yapın.",
        },
        {
            "baslik": "Nakit rezervi oluşturun",
            "aciklama": "En az 1 aylık giderinizi kenarda tutun. Beklenmedik fatura veya satış düşüşünde işiniz durmaz.",
        },
    ]

    return advice_map.get(profile, default_advice)


def fallback_analysis(summary: dict) -> dict:
    top3 = summary["en_cok_harcanan_3"]
    profile = detect_business_profile(summary)
    tavsiyeler = build_sector_advice(profile, top3)

    return {
        "isletme_profili": profile,
        "en_cok_harcanan_3": [
            {
                "kategori": item["kategori"],
                "tutar": item["tutar"],
                "yorum": f"{profile} profiline göre {item['kategori']} kalemi bütçenizde kritik; burayı kontrol etmek işinizi rahatlatır.",
            }
            for item in top3
        ],
        "tavsiyeler": tavsiyeler,
        "genel_yorum": (
            f"Verilerinize göre işletmeniz '{profile}' profiline benziyor. "
            f"Öncelikle {top3[0]['kategori'] if top3 else 'en yüksek gider'} kalemini hedef alarak "
            "kısa vadede nakit akışınızı güçlendirebilirsiniz."
        ),
        "demo_modu": True,
    }


def get_current_user():
    user_id = session.get("user_id")
    if not user_id:
        return None
    return get_user_by_id(user_id)


def mask_text(text: str, seed: str) -> str:
    if not text:
        return "ENC::●●●●●●●●●●●●●●●●"
    chunks = []
    for index, char in enumerate(text[:120]):
        if char.isspace():
            chunks.append(" ")
        elif index % 4 == 0:
            chunks.append("●")
        else:
            chunks.append(chr(65 + (ord(char) + index + len(seed)) % 26))
    return f"ENC::{''.join(chunks)}"


def mask_ai_for_trial(ai_result: dict, user_id: int) -> dict:
    seed = str(user_id)
    masked = dict(ai_result)
    masked["isletme_profili"] = mask_text(ai_result.get("isletme_profili", ""), seed)
    masked["genel_yorum"] = mask_text(ai_result.get("genel_yorum", ""), seed)
    masked["en_cok_harcanan_3"] = [
        {
            "kategori": item.get("kategori"),
            "tutar": item.get("tutar"),
            "yorum": mask_text(item.get("yorum", ""), f"{seed}-{index}"),
        }
        for index, item in enumerate(ai_result.get("en_cok_harcanan_3", []))
    ]
    masked["tavsiyeler"] = [
        {
            "baslik": mask_text(item.get("baslik", ""), f"{seed}-b-{index}"),
            "aciklama": mask_text(item.get("aciklama", ""), f"{seed}-a-{index}"),
        }
        for index, item in enumerate(ai_result.get("tavsiyeler", []))
    ]
    masked["kilitli"] = True
    masked["kilit_mesaji"] = "Tavsiyeleri görmek için abonelik satın alın — 250 TL/ay"
    return masked


@app.route("/api/auth/register", methods=["POST"])
def register():
    data = request.get_json(silent=True) or {}
    email = (data.get("email") or "").strip()
    password = data.get("password") or ""
    name = (data.get("name") or "").strip()

    if not email or not password or not name:
        return jsonify({"success": False, "error": "Ad, e-posta ve şifre zorunludur."}), 400
    if len(password) < 6:
        return jsonify({"success": False, "error": "Şifre en az 6 karakter olmalıdır."}), 400

    try:
        user = create_user(email, password, name)
        session["user_id"] = user["id"]
        return jsonify({"success": True, "erisim": get_user_access(user)})
    except ValueError as exc:
        return jsonify({"success": False, "error": str(exc)}), 400


@app.route("/api/auth/login", methods=["POST"])
def login():
    data = request.get_json(silent=True) or {}
    email = (data.get("email") or "").strip()
    password = data.get("password") or ""

    user = authenticate_user(email, password)
    if not user:
        return jsonify({"success": False, "error": "E-posta veya şifre hatalı."}), 401

    session["user_id"] = user["id"]
    return jsonify({"success": True, "erisim": get_user_access(user)})


@app.route("/api/auth/logout", methods=["POST"])
def logout():
    session.clear()
    return jsonify({"success": True})


@app.route("/api/auth/me")
def me():
    user = get_current_user()
    return jsonify({"success": True, "erisim": get_user_access(user)})


@app.route("/api/subscribe", methods=["POST"])
def subscribe():
    user = get_current_user()
    if not user:
        return jsonify({"success": False, "error": "Abonelik için giriş yapmalısınız."}), 401

    updated = activate_subscription(user["id"])
    return jsonify(
        {
            "success": True,
            "mesaj": (
                f"Aboneliğiniz aktifleştirildi. Aylık ücret: {SUBSCRIPTION_PRICE} TL. "
                "Ödeme entegrasyonu yakında eklenecek."
            ),
            "erisim": get_user_access(updated),
        }
    )
@app.route("/")
def index():
    return render_template("index.html", subscription_price=SUBSCRIPTION_PRICE)


@app.route("/api/analyze", methods=["POST"])
def analyze():
    user = get_current_user()
    access = get_user_access(user)

    if not access["giris_yapildi"]:
        return jsonify({"success": False, "error": "Analiz yapmak için giriş yapın veya kayıt olun.", "erisim": access}), 401

    if access["erisim"] == "yok":
        return jsonify(
            {
                "success": False,
                "error": "Deneme hakkınız bitti. Devam etmek için 250 TL/ay abonelik satın alın.",
                "erisim": access,
            }
        ), 403

    if "file" not in request.files:
        return jsonify({"success": False, "error": "Dosya bulunamadı."}), 400

    file = request.files["file"]
    if not file or not file.filename:
        return jsonify({"success": False, "error": "Lütfen bir dosya seçin."}), 400

    if not allowed_file(file.filename):
        return jsonify({"success": False, "error": "Yalnızca CSV, XLS ve XLSX dosyaları desteklenir."}), 400

    try:
        raw_df = read_uploaded_file(file)
        prepared_df = prepare_dataframe(raw_df)
        summary = build_summary(prepared_df)

        try:
            ai_result = get_ai_analysis(summary)
            ai_result["demo_modu"] = False
        except Exception as ai_error:
            ai_result = fallback_analysis(summary)
            ai_result["ai_hata"] = str(ai_error)
            ai_result["ai_hata_mesaji"] = format_ai_error(ai_error)

        erisim_tipi = access["erisim"]
        if erisim_tipi == "deneme":
            ai_result = mask_ai_for_trial(ai_result, user["id"])
            mark_trial_used(user["id"])
            access = get_user_access(get_user_by_id(user["id"]))

        return jsonify(
            {
                "success": True,
                "dosya_adi": secure_filename(file.filename),
                "istatistikler": summary["istatistikler"],
                "grafikler": summary["grafikler"],
                "ai": ai_result,
                "erisim": access,
                "deneme_modu": erisim_tipi == "deneme",
            }
        )
    except Exception as exc:
        return jsonify({"success": False, "error": str(exc)}), 400


if __name__ == "__main__":
    app.run(debug=True, host="127.0.0.1", port=5000)
