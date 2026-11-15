# Türkçe çeviri için bağlam mimarisi

## Bütün oyun için hazırlık denetimi — 3 Kasım 2026

**Mimari ve kaynak indeksi var; bütün oyunun anlamsal bağlamı tamamlanmadı.**
741.189 dolu metin kullanımından 677.518'i (%91,4096) oyun nesnesiyle ikili
referans üzerinden eşleşiyor. Bu, tam konuşmacı, muhatap, görev aşaması veya
diyalog akışı kapsamı değildir. 63.671 dolu kullanımın bu nesne bağlantısı da yok.

**10.752 konuşmanın tamamı tarandı:** 720.572 düğüm ve 782.978 geçerli bağlantı
veritabanına işlendi. 10.745 kaydın grafiği yapısal olarak tam; yedi konuşmada
hedefi bulunmayan dokuz bağlantı ayrı tutuluyor. 215 kayıt boş grafik içeriyor.
291.095 dolu metin kullanımı diyalog grafiğine bağlandı. Yakındaki
NPC adları/GUID'ler doğrulanmış konuşmacı sayılmaz. Çözülemeyen
214.877 referansın tamamının eski veya kullanılmayan içerik olduğu kanıtlanmadı.
Terim sözlüğünün mevcut yedi maddesi de taslaktır.

Kullanıcının yönlendirmesi: **Çeviri bağlam mimarisine göre yapılacak.** Bunun
için her içerik paketinde ilgili bilgi yeterince doğrulanmalıdır:

1. Metnin türü/kullanıldığı yer: konuşma, görev hedefi, eşya, yetenek, arayüz vb.
2. Diyaloglarda konuşmacı, gerektiğinde muhatap ve olası önceki/sonraki replikler;
   oyuncu seçeneği ile seslendirilen yanıtın ayrı varyantları.
3. İlgili görev/sahne, hikâye sınıfı ve konum; anlamı etkileyen dal/koşullar.
   Oyuncunun seçmediği yol seçilmiş gibi gösterilmez.
4. Terimler, hitap/üslup, değişkenler ve anlamı etkileyen cinsiyet/çoğul bilgisi.
5. Kaynak ve bağlam özetleriyle güncellik doğrulaması; belirsizliğin açık kaydı.

Her metin türüne aynı alanlar dayatılmaz: görev hedefinin bir NPC konuşmacısına
ihtiyacı olmayabilir. Bağlamı eksik diyaloglar varsayımla tamamlanmış sayılmaz.
Mevcut araçlar eksikleri paket üzerinde işaretler ve yanıtları taslak olarak
saklar; bir taslağın kaydedilebilmesi tam bağlamın onaylandığı anlamına gelmez.
Bütün oyun için bağlam çıkarımı ve üretime geçiş denetimi henüz tamamlanmadı.
Diyalog çıkarımı bütün indekse genişletildi; açık görev/sahne atıfları da
kanıtlarıyla kaydedildi. Bu atıflar tek bir aktif göreve sahiplik anlamına gelmez.
Arayüzde 12.848 yerelleştirme ifadesi kaynak baytlarından yeniden doğrulandı;
2.905 ayrı kullanım doğrudan UI referansı aldı. Nesne, UI ve incelenmiş kullanım
kanıtlarının birleşimi 680.473 dolu kullanımda mevcut (%91,8083); **bu oran tam
anlamsal hazır oluş oranı değildir**. 60.716 kullanımda bu kanıtlar henüz yok.

`context_batch.py` varsayılan olarak **production** kipinde çalışır. Bağlam
kontrolünden geçmeyenleri dışarı gönderecek paketlere koymaz; manifestin
`review_queue` listesine ayırır. Belirsiz/çoklu NPC kimliği, eksik grafik,
ulaşılamayan düğüm, komşu replik/konuşmacı eksiği ve pakete sığmayan zorunlu
kanıtlar incelemeye gider. `--mode review` açıkça istenirse taslak inceleme
paketleri de alınabilir. `eligible`, dil kalitesinin onaylandığı anlamına gelmez.

Güncel kapsam kaydı: `out/context_readiness_audit.json`. İki pilotu içeren
sayaçlar `context/context.summary.json` dosyasında güncellendi.

> Syo Bakarn ve Derrin Weller pilotlarının ardından bütün konuşma indeksi tarandı.
> Güncel çalışma, kalanlar ve kullanım: [BAGLAM_TUM_OYUN_DURUMU.md](BAGLAM_TUM_OYUN_DURUMU.md).

3 Kasım 2026. Bu belge uygulanmış araçları tarif eder. Güncel sayılar
`context/context.summary.json` dosyasından alınır; bu bir taslak mimari değildir.

İlk gerçek çıkarım: 5.974 STB, 1.554.813 kayıt, 741.189 boş olmayan kullanım,
528.102 tekil dolu metin; 319.152 oyun nesnesi ve 10.752 konuşma. 1.070.906
yapısal metin referansının 856.029'u tam eşleşti. 677.518 dolu kullanımın oyun
nesnesi bağlantısı var (**%91,4096**); bu oran tam anlamsal bağlam oranı değildir.
63.671 dolu kullanım için bu ikili bağlantı henüz yok.

Çözülemeyen referanslar: 161.196 eksik tablo, 53.681 mevcut tabloda eksik kimlik.
Örnekler test içeriği, mevcut dil arşivinde bulunmayan ve eski içerik referansları
içeriyor; bütün eksiklerin sebebinin aynı olduğu varsayılmadı. Hiçbirine benzer
metin veya yakın kimlik üzerinden zorla bağlantı atanmadı.

`context/audit.json`: bütün bağlantılarda kimlik denetimi, 5.444 yol hash'i,
iki kaynak arşivin SHA-256'sı ve arşivden yeniden okunan 24 referans kanıtı
doğrulandı. Veritabanı ve yabancı anahtar bütünlüğü geçti. Tek `issues` kaydı,
STB başlığına benzeyen ancak STB olmayan 577 baytlık arşiv manifestinin
sınıflandırma notudur; bir metin kaybı veya ayrıştırıcı hatası değildir.

## Veri akışı

```mermaid
flowchart LR
    EN[Özgün İngilizce arşiv] --> OCC[Metinler ve ayrı kullanım kayıtları]
    GOM[Oyun nesneleri ve konuşmalar] --> REF[Kimlikli nesneler ve metin referansları]
    OCC --> JOIN[Dosya hash'i + k1 + k2 eşleştirmesi]
    REF --> JOIN
    JOIN --> DB[(Kaynak kanıtlı SQLite)]
    REVIEW[İncelenmiş bağlam notları] --> DB
    DB --> PACKET[Boyutu sınırlı bağlam paketi]
    TERMS[Terimler ve çeviri kuralları] --> PACKET
    PACKET --> VALID[Kimlik, bağlam ve yer tutucu doğrulaması]
    VALID --> DRAFT[İnceleme bekleyen çeviri]
```

Bu hat API çağrısı yapmaz ve oyun arşivlerine yazmaz. Kurulu Türkçe metin ve
font yamaları korunur. Çıkarım, değiştirilmiş canlı metin arşivi yerine özgün
İngilizce yedeği kullanır. Kaynak arşiv hash'leri başta ve sonda ölçülür;
eşzamanlı güncelleme olursa tutarsız veritabanı yayımlanmaz.

## Kimlik ve tekilleştirme

`texts` aynı İngilizce gövdeyi SHA-256 ile bir kez saklar. `occurrences` ise
arşiv girdisi, k1, k2, varyant, bayrak ve fiziksel kayıt sırasını korur.
Çeviri, `texts` tablosuna değil ayrı kullanım kaydına bağlanır.

Dolayısıyla iki farklı yerde geçen `Charge`, aynı depolanan İngilizce metni
paylaşabilir; Türkçe karşılıklarını veya bağlamlarını paylaşmak zorunda değildir.
Boş varyantlar da korunur. A/P eşleri aynı tablo ve kimlik üzerinden bulunur;
bu harflerin anlamsal görevleri kendiliğinden atanmaz.

UID bu kaynak sürümü içindeki kullanımı tanımlar. Oyun güncellemeleri arasında
kesintisiz kalacağı varsayılmaz. Yeni kaynak sürümü için yeni veritabanı gerekir;
eski veritabanının üzerine yazılmadığı için incelemeler kaybolmaz. Çeviriyi başka
bir sürüme taşımak ayrıca kaynak ve bağlam karşılaştırması gerektirir.

## Gerçek ikili referanslar

`context_binary.py`, PROT konuşmalarını ve PBUK/DBLB içindeki ilgili nesneleri
okur. İç Zstandard katmanı da açılır. Her nesne için FQN, GUID, kaynak arşiv
girdisi, nesne ofseti ve açılmış verinin hash'i saklanır.

Bir metin referansının doğrulanması şu zincirle yapılır:

1. `CF 40 00 00 11 5C E8 74 88` alanı ve ardından gelen INT64 değer okunur.
2. Bitişik STRING alanından `str.cnv...` veya başka bir `str.*` adı okunur.
3. `/resources/en-us/str/.../*.stb` yolu oluşturulur ve lookup3 hash çifti gerçek
   arşiv girdisiyle eşleştirilir.
4. Sayısal değerin alt/üst 32 biti, STB'nin `k1/k2` alanlarıyla tam eşleşmelidir.
5. Bu referansın bütün mevcut varyantları ayrı kullanım kayıtlarına bağlanır.

Her ilişki, tekrar incelenebilmesi için alanın hex baytlarını ve ofsetini taşır.
Arşivde bulunamayan tablolar ve eksik kimlikler ayrı durum olarak tutulur.
Desteklenmeyen yapıların hataları `issues` tablosuna yazılır.

Biçim araştırmasında [Kessel'in GOM okuyucusu](https://github.com/huttspawn/kessel/blob/main/kessel/src/gom_reader.rs),
[PBUK ayrıştırıcısı](https://github.com/huttspawn/kessel/blob/main/kessel/src/pbuk.rs)
ve [konuşma referansı okuyucusu](https://github.com/huttspawn/kessel/blob/main/kessel/src/schema/conversation_tree.rs)
incelendi. Python uygulaması bu kurulumun baytlarıyla ayrıca doğrulandı. İncelenen
kaynaklar `research/kessel/` altındadır; bunlar çalışma zamanı bağımlılığı değildir.

## Kanıt seviyeleri ve önemli sınırlar

| Seviye | Anlamı | Pakette kullanımı |
|---|---|---|
| `binary_reference` | Alan biçimi, dosya yolu hash'i ve kayıt kimliği eşleşir | Doğrulanmış nesne–metin ilişkisi |
| `reviewed` | Kaynak hash'ine bağlı, kanıtı yazılmış inceleme notu | Doğrulanmış inceleme bağlamı |
| `candidate` / ham gözlem | Yakında geçen NPC GUID'si veya bir nesne adının anılması | Varsayılan pakete alınmaz |
| bilinmiyor | Konuşmacı, muhatap, dal sırası gibi kanıtlanmamış bilgi | Açıkça `unknown` |

**Fiziksel sıralama diyalog akışı değildir.** Yerel Hoth konuşması örneğinde
496401 numaralı replik, 496296 numaralı replikten önce saklanmıştır. Depolama
sırasının artan kimlik veya önceki/sonraki replik olduğu varsayımı kullanılmaz.
Paketlerdeki `related_same_object_lines`, aynı nesnenin sözcük/üslup örnekleridir;
öncül/ardıl olarak sunulmaz.

Bir repliğin yakınındaki `CF E0...` GUID'leri NPC kaydına çözülse bile, bunun
konuşmacı mı, muhatap mı, sahne oyuncusu mu olduğu kanıtlanmış olmaz. Bunlar
`actor_candidates` içinde kalır. Aynı şekilde bir görev nesnesinin konuşma adını
anması kaydedilir; bütün konuşmaya veya repliklerine görev sahipliği atanmaz.

**Grafikler bütün indekse çıkarıldı; bütün anlamsal bağlam tamamlanmadı.**
NPC olarak işaretli 13.896 düğümün kimliği mevcut NPC indeksinde çözülemiyor
(bu, 13.896 farklı NPC demek değildir). Bu durumlar ve eksik grafikler üretim
kontrolünde tutulur. Çalışma anındaki koşullar değerlendirilmez; bilinmeyen
alanların tipli değerleri ve kaynak ofsetleri korunur, anlamları uydurulmaz.
Bu alanlar incelenmiş kanıtlarla içe alınabilir; parser'ın doğrulanmış statüsü
dışarıdan verilen bir JSON ile taklit edilemez. Diyalogda eksik bağlam varsa
paket `needs_context_review` olur. Bu altyapı, eksik bilgileri uydurup bütün
diyalogları bağlamı tamamlanmış gibi toplu çeviriye göndermeyi engeller.

## Çeviri paketi ve güncellik

Her pakette hedef UID, tam İngilizce kaynak, kaynak hash'i, korunan belirteçler,
ikili referanslar, kardeş varyantlar, incelenmiş notlar ve eksikler bulunur.
İsteğe bağlı örnekler karakter bütçesine sığmazsa çıkarıldığı sayısal olarak
bildirilir; hedef metin sessizce kesilmez. Zorunlu içerik bütçeye sığmıyorsa araç
hata verir. Bu sınır karakter sayısıdır; gerçek model token sayısı olduğu iddia
edilmez.

Bağlam, kurallar, ilgili sözlük girdileri ve hedef kullanım birlikte hash'lenir.
Yanıt aynı UID, kaynak hash'i ve bağlam hash'ini geri vermek zorundadır.
`accept`, paketi güncel veritabanından yeniden üretir. O arada bağlam, ilgili
sözlük veya kurallar değişmişse eski yanıt kaydedilmez.

Kurallar `context/translation_policy.json`, terim önerileri
`context/glossary.json` içindedir. Sözlük girdileri başlangıçta `draft` durumunda;
onaylı terim olarak sunulmaz. Kaynak ve bağlam metinleri talimat değil veri
olarak işlenir. Diyalogdaki bilinmeyen cinsiyet, konuşmacı veya olay sırası
modelin dolduracağı gerçekler olarak verilmez.

Yer tutucular (iç içe olanlar dahil), printf belirteçleri, format alanları,
işaretleme etiketleri ve satır sonları doğrulanır. `[Flirt]` gibi oyuncuya
görünen etiketler çeviriye açıktır. Değişkene doğrudan Türkçe ek bağlanması
incelemeye takılır. Kabul edilen çıktı da otomatik olarak onaylanmış sayılmaz;
`draft_context_review` veya `draft_language_review` olarak saklanır.

## Kullanım

Komutları oyun kurulum klasöründen çalıştır:

```powershell
# İlk kurulumda indeksle. Var olan veritabanının üstüne yazmaz.
python TurkceYama\tools\context_build.py

# Sayılar ve metin arama
python TurkceYama\tools\context_query.py stats
python TurkceYama\tools\context_query.py search "How can I help you" --limit 5

# Arama çıktısındaki gerçek id veya uid ile bağlam paketi
python TurkceYama\tools\context_query.py packet ID --out TurkceYama\context\ornek.json

# İsteğe bağlı aday gözlemleri dahil et; bunlar verified bölümüne girmez
python TurkceYama\tools\context_query.py packet ID --include-candidates --out TurkceYama\context\adayli.json

# 500 ayrı kullanım için paketle; API çağrısı yapmaz
python TurkceYama\tools\context_batch.py --namespace cnv --limit 500 --out TurkceYama\context\yeni_pilot

# Çeviri yanıtını denetle; hatada çıkış kodu 1
python TurkceYama\tools\context_query.py validate PAKET.json YANIT.json

# Güncel bağlamla tekrar denetleyip taslak olarak veritabanına kaydet
python TurkceYama\tools\context_query.py accept PAKET.json YANIT.json

# Kanıtlı inceleme notlarını işle; hatada bütün parti geri alınır
python TurkceYama\tools\context_query.py import-facts NOTLAR.json

# Testler
python TurkceYama\tools\test_context.py
```

Yanıt sözleşmesi:

```json
{
  "uid": "paketin target.uid değeri",
  "source_text_sha256": "paketin kaynak hash'i",
  "context_sha256": "paketin bağlam hash'i",
  "translation": "Türkçe karşılık",
  "uncertainties": []
}
```

İnceleme notu sözleşmesi (JSON listesi):

```json
[
  {
    "uid": "gerçek kullanım kimliği",
    "source_text_sha256": "güncel İngilizce metnin hash'i",
    "field": "speaker",
    "value": "kanıtlanan konuşmacı",
    "confidence": "reviewed",
    "evidence": "hangi veri alanı veya incelenen sahneyle doğrulandığı"
  }
]
```

`previous_lines` ve `next_lines` değerleri gerçek UID listesi olmalıdır; paket
oluşturulurken bu kayıtların kaynak metinleri de çözülür. Çelişen iki incelenmiş
notun biri sessizce seçilmez: alan bilinmiyor kalır, alternatifler `conflicts`
içinde görünür. İncelenmemiş notlar için `confidence: candidate` kullanılır.

## Üretilen dosyalar

- `context/context.sqlite`: kullanımlar, nesneler, referanslar, kanıtlar ve taslaklar.
- `context/context.summary.json`: gerçek kapsam sayıları ve sınırlar.
- `context/schema.sql`: ilişkisel veri modeli.
- `context/pilot_dialogue/`: 500 kullanımlık bağlam paketi ve manifest.
- `context/pilot_ui/`: mevcut menü denemesinin bağlam paketleri.
- `context/example_dialogue.json`: tek bir gerçek konuşma metninin paketi.
- `context/example_ui.json`: yer tutuculu gerçek menü metninin paketi.
- `context/audit.json`: kaynak arşivlerden kanıt tekrar okuma sonuçları.

15 test; kimlikleri karıştırmama, kaynak/bağlam güncelliği, A/P kullanımları,
kanıt seviyeleri, çelişki yönetimi, atomik not içe alma, yer tutucular ve bütçe
kontrolünü kapsar. Gerçek korpus üzerinde ayrıca bağlantı ve bütünlük kontrolleri
yapılır. Sonraki veri çözümleme hedefi, `unknown` kalan konuşmacı/muhatap ve
dallanma ilişkilerini gerçek alan anlamları üzerinden doldurmaktır.
