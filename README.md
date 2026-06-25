# Finansal Analiz SaaS (MVP)

Yapay zeka destekli gelir-gider analiz paneli. Excel/CSV yükleyin, grafikleri ve tavsiyeleri anında görün.

## Klasör Yapısı

```
SaaS/
├── app.py                 # Flask backend (API + dosya işleme + AI)
├── requirements.txt       # Python bağımlılıkları
├── .env.example           # API anahtarı şablonu
├── ornek_veri.csv         # Test için örnek veri
├── templates/
│   └── index.html         # Dashboard arayüzü (Tailwind + Chart.js)
└── README.md
```

## Kurulum (Adım Adım)

### 1. Sanal ortam oluşturun

```powershell
cd "C:\Users\sanse\OneDrive\Masaüstü\SaaS"
python -m venv venv
.\venv\Scripts\Activate.ps1
```

### 2. Kütüphaneleri yükleyin

```powershell
pip install -r requirements.txt
```

### 3. API anahtarını ayarlayın

```powershell
copy .env.example .env
```

`.env` dosyasını açıp `GEMINI_API_KEY` değerini kendi anahtarınızla değiştirin.

Anahtarı [Google AI Studio](https://aistudio.google.com/apikey) adresinden ücretsiz alabilirsiniz.

Anthropic kullanmak isterseniz:

```
AI_PROVIDER=anthropic
ANTHROPIC_API_KEY=sk-ant-...
```

### 4. Uygulamayı başlatın

```powershell
python app.py
```

Tarayıcıda açın: **http://127.0.0.1:5000**

### 5. Test edin

`ornek_veri.csv` dosyasını sürükleyip bırakın.

## CSV Formatı

En az şu sütunlardan biri olmalı:

| Sütun   | Alternatif isimler                          |
|---------|---------------------------------------------|
| Tarih   | date, islem_tarihi                          |
| Kategori| category, tur, kalem                        |
| Tutar   | amount, miktar, toplam                      |
| Tip     | type, gelir/gider (Gelir veya Gider)        |

Örnek:

```csv
Tarih,Kategori,Açıklama,Tutar,Tip
2025-01-05,Kira,Dükkan kirası,15000,Gider
2025-01-10,Satış,Günlük satış,8500,Gelir
```

## Notlar

- API anahtarı yoksa uygulama **demo modunda** çalışır (Pandas analizi + varsayılan tavsiyeler).
- Maksimum dosya boyutu: 16 MB.
- Desteklenen formatlar: `.csv`, `.xlsx`, `.xls`
