# UDF Dönüştürücü

Word belgelerini (.docx, .doc) UYAP Doküman Editörü'nün `.udf` biçimine biçimi bozmadan çeviren web uygulaması.

- Herkese açık, **IP başına rate-limit**'li dönüştürme
- **Tek kullanımlık davet kodu** ile hesap açma; davet kodlarını yalnızca yönetici (siz) komut satırından üretir
- Hesabın **izin türüne** göre limit (ör. `standart`: saatte 60, `sinirsiz`: limitsiz). Türler `.env` dosyasından tanımlanır
- Yüklenen belgeler diske yazılmaz, yalnızca dönüştürme süresince bellekte tutulur

## Hızlı kurulum (Docker Compose)

```bash
cp .env.example .env
# .env içinde SECRET_KEY'i doldurun:  openssl rand -hex 32
docker compose up -d --build
docker compose exec app python -m app.cli davet olustur --tur sinirsiz --not "kendim"
```

Uygulama `127.0.0.1:8000` adresinde dinler. Bunu HTTPS sağlayan bir ters vekilin (Caddy, nginx, Traefik) arkasında yayınlayın. Caddy örneği:

```
udf.alanadiniz.com {
    request_body {
        max_size 25MB
    }
    reverse_proxy 127.0.0.1:8000
}
```

nginx kullanıyorsanız `client_max_body_size 25m;` ve `proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;` ekleyin. Limitler gerçek istemci IP'sine göre uygulanır. Bu IP, yalnızca ters vekilden gelen `X-Forwarded-For` başlığından okunur (`FORWARDED_ALLOW_IPS`).

HTTPS olmadan (yalnızca yerel deneme için) çalıştıracaksanız `.env` içinde `COOKIE_SECURE=false` yapın.

## Production işletimi

**Yayına almadan önce**
- `.env` içinde güçlü bir `SECRET_KEY` olmalı (`openssl rand -hex 32`) ve `COOKIE_SECURE=true` kalmalı.
- Port yalnızca `127.0.0.1`'e açıktır; dışarıya yalnızca HTTPS ters vekil üzerinden erişilmelidir. Ters vekildeki gövde sınırını `MAX_UPLOAD_MB`'nin biraz üstünde tutun.
- Limitleri (`ANON_RATE_LIMIT`, `TIERS_JSON`) ve `WORKERS` / `MAX_CONCURRENT_CONVERSIONS` değerlerini sunucunuzun CPU sayısına göre ayarlayın. Bellek sınırı `docker-compose.yml` içinde 1 GB'tır.

**Güncelleme**

```bash
git pull
docker compose up -d --build
```

Veritabanı şeması açılışta otomatik oluşturulur. Veriler `udfgen-data` volume'ünde kalır.

**Yedekleme** (uygulama çalışırken güvenlidir)

```bash
docker compose exec app python -m app.cli yedek /data/yedek-$(date +%F).sqlite3
docker compose cp app:/data/yedek-$(date +%F).sqlite3 ./yedekler/
```

**İzleme**
- `GET /healthz` veritabanına erişimi de denetler; Docker healthcheck bunu kullanır.
- Loglar `docker compose logs -f app` ile izlenir. `LOG_LEVEL` ile ayrıntı düzeyi değiştirilebilir.
- Belge içerikleri ya da dosya adları loglanmaz; yalnızca istek satırı ve hatalar yazılır.

**Güvenlik önlemleri**
- Konteyner root olmayan kullanıcıyla, salt-okunur kök dosya sistemiyle, tüm Linux yetkileri düşürülmüş (`cap_drop: ALL`) ve `no-new-privileges` ile çalışır.
- Fazla büyük istekler, gövde okunmadan ya da diske yazılmadan reddedilir.
- Zip bombası, XXE ve resim "decompression bomb" saldırılarına karşı koruma vardır.
- CSRF koruması ve sıkı bir Content-Security-Policy uygulanır.
- Giriş ve kayıt denemeleri limitlidir.
- Parolalar scrypt ile saklanır.
- Davet kodları ve oturum anahtarlarının yalnızca özetleri (hash) tutulur.

**CI**: Her push'ta testler çalışır, Docker imajı derlenir ve imaj salt-okunur modda başlatılarak .docx ve .rtf (LibreOffice yolu) dönüştürme duman testinden geçirilir (`scripts/smoke_test.sh`).

## Yönetim komutları

```bash
# Davet kodu üret (kod yalnızca bir kez gösterilir; veritabanında özeti tutulur)
docker compose exec app python -m app.cli davet olustur --tur sinirsiz --adet 3 --gun 30 --not "Büro"
docker compose exec app python -m app.cli davet listele --hepsi
docker compose exec app python -m app.cli davet iptal 4

# Kullanıcılar
docker compose exec app python -m app.cli kullanici listele
docker compose exec app python -m app.cli kullanici tur ahmet sinirsiz
docker compose exec app python -m app.cli kullanici devre-disi ahmet
docker compose exec app python -m app.cli kullanici parola ahmet

# Tanımlı izin türleri ve limitler
docker compose exec app python -m app.cli turler
```

Davet kodunu doğrudan bağlantıyla da paylaşabilirsiniz: `https://udf.alanadiniz.com/kayit?kod=XXXXX-XXXXX-XXXXX-XXXXX`

## İzin türleri ve limitler

`.env` içindeki `TIERS_JSON` ile istediğiniz kadar tür tanımlayabilirsiniz:

```
TIERS_JSON={"standart": {"label": "Standart", "limits": "60/hour;300/day"}, "buro": {"label": "Büro", "limits": "500/day"}, "sinirsiz": {"label": "Sınırsız", "limits": ""}}
```

- Boş limit (`""`) limitsiz demektir.
- Birden fazla pencere `;` ile ayrılır. Birimler: `second`, `minute`, `hour`, `day`; `20/15minute` gibi katlar da yazılabilir.
- Anonim ziyaretçiler için `ANON_RATE_LIMIT` geçerlidir. IPv6 adresleri /64 ağı bazında sayılır.
- Bir türü kaldırırsanız o türdeki kullanıcılar `DEFAULT_TIER` limitine tabi olur.

## Dönüştürmenin doğruluğu

UDF biçimi resmi olarak belgelenmemiştir. Biçim bilgileri iki kaynaktan doğrulandı:
- UYAP'ın ürettiği gerçek bir `.udf` dosyası
- Resmi UYAP Editör 5.4.20 paketindeki (rayp.adalet.gov.tr) okuyucu ve yazıcı sınıfları

Bu kaynaklardan doğrulanan noktalar:

- `content.xml` (format 1.8): metin CDATA içinde. Her paragraf `\n` ile biter. Öğeler metne UTF-16 ofsetleriyle bağlanır.
- Öznitelikler Java Swing `StyleConstants` adlarıyla yazılır: `family`, `size` (tam sayı), `bold`, `italic`, `underline`, `strikethrough`, `superscript`, `subscript`, `foreground`/`background` (işaretli ARGB), `Alignment`, `LeftIndent`, `RightIndent`, `FirstLineIndent`, `Hanging`, `SpaceAbove`, `SpaceBelow`, `LineSpacing`, `TabSet="konum:hiza:dolgu"`.
- Resimler: `<image imageData="base64" width height>`. Boyut punto cinsindendir ve editör bu boyutu uygular.
- Tablolar: `columnCount`, `columnSpans`, `border` (`borderTable` / `borderRow` / `borderCell` / `borderNone`). Sayfa sonu: `<page-break>`. Üst ve alt bilgi: `<header>` / `<footer>`. Sayfa numarası: `pageNumber-*`.
- Kâğıt boyutu kodları (1=A4, 2=A5, 3=Letter, 5=Legal …) ve yatay sayfada kenar boşluklarının döndürülmesi.

Word'ün biçim zinciri bütünüyle çözülür; her metin parçası UDF'e kesin değerlerle yazılır. Bu zincir şunları kapsar:
- Varsayılanlar, paragraf, karakter ve tablo stilleri; koşullu tablo biçimleri (başlık satırı, bantlar)
- Tema yazı tipleri, doğrudan biçimlendirme
- Liste numaraları, Word'de göründüğü gibi metne çevrilir: `1.`, `1.2.`, `a)`, `IV-`, madde imleri. Böylece UYAP'ta da numaralar birebir aynı kalır.

### Bilinen sınırlamalar (UYAP editörünün desteklemedikleri)

| Word | UDF karşılığı |
|---|---|
| Birleştirilmiş hücreler | UDF'de hücre birleştirme yok. Farklı sütun düzenindeki satırlar ardışık tablolara bölünür; görünüm korunur. Dikey birleştirmede alt hücreler boş kalır. |
| İç içe tablo | İç tablonun içeriği hücrede paragraflar olarak yer alır. |
| Kayan resim, metin kutusu | Satır içine ya da paragrafın altına alınır. |
| Dipnot / son not | Metinde üst simge numara olarak kalır, not metni belgenin sonuna eklenir. |
| Sayfa numarası alanı | UYAP'ın kendi sayfa numaralandırması (alt bilgide) kullanılır. |
| Satır sonu (Shift+Enter) | Swing'de karşılığı olmadığından aynı biçimde yeni paragrafa bölünür. |
| EMF/WMF çizimler, grafik, SmartArt | Aktarılamaz (uyarı gösterilir). |
| Çok sütunlu sayfa, bölüm başına farklı sayfa yapısı | İlk bölümün sayfa yapısı kullanılır. |
| İlk sayfası farklı üst bilgi | Üst bilgi 2. sayfadan başlatılır. |

Her dönüştürmede bunlardan etkilenen durumlar için kullanıcıya uyarı gösterilir.

## Yerel geliştirme

```bash
python3 -m venv .venv
.venv/bin/pip install -r requirements-dev.txt
.venv/bin/python -m pytest -q
SECRET_KEY=$(openssl rand -hex 32) COOKIE_SECURE=false DATA_DIR=./data-dev .venv/bin/uvicorn app.main:app --reload
```

`.doc` desteği için makinede LibreOffice (`soffice`) bulunmalıdır. Docker imajında varsayılan olarak kuruludur.

## Yapı

```
app/
  converter/        Word → UDF dönüştürücü (web'den bağımsız; tek başına kullanılabilir)
    docx_reader.py  OOXML okuyucu, stil zinciri, liste/tablo/resim/alan işleme
    numbering.py    Word liste numaralandırması
    udf_writer.py   UDF (content.xml) yazıcı ve yapısal doğrulayıcı
    images.py       Resim normalleştirme (PNG/JPEG, kırpma, 300 dpi sınırı)
    ooxml.py        Güvenli paket okuma (zip bombası/XXE korumalı)
  accounts.py       Kullanıcılar, davet kodları, oturumlar
  ratelimit.py      SQLite tabanlı kayan pencere limitleyici
  main.py           FastAPI uygulaması
  cli.py            Yönetim komutları
tests/              pytest testleri
```

Dönüştürücüyü kod içinden kullanmak için:

```python
from app.converter import convert_word
result = convert_word(open("dilekce.docx", "rb").read(), "dilekce.docx")
open("dilekce.udf", "wb").write(result.data)
print(result.warnings)
```
