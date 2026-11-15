# SWTOR Türkçe yama: imzayı koruyan deneme

> **Yeni bulgu:** İmzalı tabloyu birebir koruma zorunluluğu kalkabilecek gibi
> görünüyor: aynı lookup3 özetini veren değiştirilmiş tablo, özgün RSA imzasıyla
> çevrimdışı doğrulandı. Konuşma bloğu 7.326 → 8.875 bayta büyütüldü.
> Oyun içi doğrulama bekleniyor. Ayrıntılar:
> [BOYUT_SERBEST_CALISMASI.md](BOYUT_SERBEST_CALISMASI.md).
> Aşağıdaki bölüm önceki sabit boyut yöntemini belgeliyor.

Tarih: 3 Kasım 2026. Bu belge, eski RAPOR.md içindeki varsayımların güncel doğrulamasıdır.

110 Türkçe dizge içeren deneme arşivi üretildi ve oyun kurulumuna uygulandı.
Özgün `ft.sig` ve imzaya giren baytlar aynen korunuyor; istemcideki açık anahtarla
yapılan bağımsız RSA doğrulaması geçiyor. **Oyun içi görüntü henüz doğrulanmadı.**
Bu, tamamlanmış bir oyun çevirisi değildir. Çalışma imza engeli ve küçük bir
arayüz denemesiyle sınırlıdır; Gemini anahtarları kullanılmadı.

## Bulgular

### İmza gerçekten var; yeni imza üretmek gerekmiyor

Yerel Ghidra dökümündeki çağrı zinciri:

| Adres | Gözlenen davranış |
|---|---|
| `0x1407c34d0` | `ft.sig` dosyasını açar, içinden sekiz baytlık değer çıkarır, tablo özetiyle karşılaştırır. |
| `0x1407c4c90` | Kayıtları unsigned `(sh, ph)` sırasına koyar, her kayıttan 22 bayt üretir. |
| `0x1409c05d0` | lookup3 / `hashlittle2` özeti. |
| `0x1409b54f0` | İstemcide `0x141ab8010` adresindeki açık anahtarı yükler. |
| `0x1409b5230`, `0x1409b53c0` | Uzunluk önekli RSA bloklarını işler; çözülen verinin ortadaki üçte birini alır. |

Özgün arşiv için bağımsız Python doğrulamasının sonucu:

```text
RSA modulus:              1537 bit
RSA public exponent:     65537
ft.sig uzunluğu:          195 bayt = 2 bayt uzunluk + 193 bayt RSA bloğu
RSA'dan çıkan veri:       ffffffffffffffff 7f271054ab841926 ffffffffffffffff
Ortadaki 8 bayt (LE):     0x261984ab5410277f
Hesaplanan lookup3 özeti: 0x261984ab5410277f
İmzaya giren veri:        131472 bayt = 5976 × 22
```

Bu gözlenen özel RSA veri biçimidir; standart RSA-PSS veya PKCS#1 imza biçimi
olarak adlandırılmadı. Özel anahtar çıkarılmadı ve yeni imza üretilmedi.

Her kayıt için imzaya giren baytlar, little-endian olarak:

```text
csize:u32 | comp:u16 | sh:u32 | ph:u32 | crc:u32 | hsize:u32
```

`offset`, `usize`, metadata içindeki SHA-256 baytları ve dosya içeriği bu özete
girmiyor. `hsize` (metadata uzunluğu) giriyor. Dolayısıyla hedef STB'nin içeriği
değişirken `csize`, `comp`, `sh`, `ph`, `crc`, `hsize` aynı tutulursa özgün
tablo imzası geçerli kalabiliyor. Araç, yalnız özet eşitliğini değil, imzalanan
131472 baytın birebir eşitliğini de denetliyor.

Önceki `crc` tek-bit deneyi, alanın tablo imzasına dahil olduğunu gösterir.
Bu deney tek başına `crc`nin içerik üzerinden yeniden hesaplandığını kanıtlamaz.
İncelenen `ReadFile` yolu (`0x1409accb0`) içerik `crc`si hesaplamıyor.

### Sıkıştırılmış boyut nasıl korundu?

Hedef: `(sh, ph) = (f6ba8263, 67e36c69)`, HUD/ESC menüsü tablosu.

1. 123 kayıt kimliği ve ilk 14 baytlık kayıt başlıkları aynen korunur.
2. Önceden hazırlanmış çevirilerden 110 dizge kullanılır. Dört uzun açıklama
   anlamı korunarak kısaltılır; bunlar `pilot_tr.json` içinde görülebilir.
3. Aynı metinler ortak veri ofsetini kullanır. İstemcinin STB yükleyicisi
   (`0x140a9b3b0`) `offset + length <= image_size` kontrolü yapıyor; metinlerin
   ayrı ve bitişik kopyalarını zorunlu tutmuyor.
4. Zstandard seviye 19 ile içerik **1752 bayta** iner.
5. Sonuna **20 baytlık geçerli bir skippable frame** eklenir: 8 bayt başlık ve
   12 bayt veri. Böylece `csize` **1772 bayt** kalır.
6. Hedef blok aynı dosya konumunda değiştirilir. Metadata SHA-256 yenilenir;
   tablodaki yalnız `usize` güncellenir: **5174 → 5152**.

Dosyaya rastgele sıfır eklemek geçerli Zstandard dolgusu değildir. Kullanılan
çerçeve [Zstandard biçim tanımında](https://github.com/meta/zstd/blob/dev/doc/zstd_compression_format.md#skippable-frames)
belirtilen `0x184D2A50` magic değeriyle başlar. İstemcinin açma yordamında
(`0x140482e70`) aynı magic aralığını atlayan dal açıkça bulunuyor.

Arşiv boyutu ve blok konumu korunur. Bu, eski konum değiştirme deneyine de
ihtiyaç bırakmaz. Sabit sıkıştırma bütçesine sığmayan bir çeviri için araç
durur; imzalı alanları sessizce değiştirmez. **Bu yöntem her uzunluktaki tam
çevirinin otomatik olarak sığacağını kanıtlamaz.**

### Metadata SHA-256 konusunda düzeltme

Bilinen özgün arşivde 5977 bloğun tamamı okunabiliyor; 5878 metadata SHA-256
değeri içerikle eşleşiyor, **99 değer eşleşmiyor**. Özgün arşiv ve mevcut yedek
birebir aynı. Bu durum, her metadata SHA-256 değerinin istemci tarafından
zorunlu olarak doğrulandığı varsayımını desteklemiyor.

Yeni araç bu 99 kaydın anahtarlarını manifestte saklıyor. Deneme arşivinin aynı
99 uyuşmazlığı taşıdığını, yeni uyuşmazlık eklemediğini ve hedef bloğun yeni
SHA-256 değerinin doğru olduğunu doğruluyor. Hedef dışındaki bütün baytların
özgün arşivle aynı kalması da kontrol ediliyor.

## Dosyalar ve kullanım

| Dosya | İşlev |
|---|---|
| `tools/signature_audit.py` | Arşivi yalnız okuyarak RSA, tablo özeti, boyut ve metadata denetimi. |
| `tools/signature_preserving_patch.py` | Denemeyi kopyada oluşturur; `--apply`, `--restore`, `--check`. |
| `tools/test_signature_preserving.py` | Canlı arşive yazmayan regresyon testleri. |
| `pilot_tr.json` | 110 kaydın kimliği, İngilizce kaynağı ve Türkçe karşılığı. |
| `out/imza_korumali_deneme.tor` | Doğrulanmış deneme arşivi. |
| `out/imza_korumali_deneme.json` | Hash'ler, doğrulama sonuçları, metadata uyuşmazlık listesi. |
| `IMZALI_DENEME_UYGULA.bat` | Oyun ve launcher kapalıyken denemeyi üretip uygular. |
| `GERI_AL.bat` | Tanınan denemeyi özgün yedekle değiştirir. Eski dosyadaki bozuk yol düzeltildi. |

Komutlar oyun kurulum klasöründen çalıştırılır:

```powershell
# Yalnız kopya üret
python TurkceYama\tools\signature_preserving_patch.py

# Uygula / kontrol et / geri al
python TurkceYama\tools\signature_preserving_patch.py --apply
python TurkceYama\tools\signature_preserving_patch.py --check
python TurkceYama\tools\signature_preserving_patch.py --restore

# İmza ve bütün payload'ları denetle, özgünle karşılaştır
python TurkceYama\tools\signature_audit.py Assets\swtor_en-us_global_1.tor --full --compare TurkceYama\backup\swtor_en-us_global_1.tor.orig

# Çevrimdışı testler
python TurkceYama\tools\test_signature_preserving.py
```

Araçlar bu istemci ve kaynak hash'ine sabitlenmiştir. Oyun güncellenirse
tanınmayan arşivin üstüne yazılmaz. Uygulama ve geri alma geçici dosya üzerinden
atomik yapılır. Oyun veya launcher açıkken değiştirme engellenir. Yedek korunur.
EXE değiştirilmez; Frida kullanılmaz; ağa istek gönderilmez.

## Doğrulama sonucu

Dokuz test geçti. İmzaya giren altı alanın her birindeki tek-bit değişiklik
reddediliyor; bozuk RSA bloğu, yeni metadata bozulması, yanlış yer tutucu,
yetersiz sıkıştırma bütçesi ve tanınmayan canlı arşiv senaryoları denetlendi.
Yükle/geri-al turu geçici dosyada doğrulandı. Bütün 5977 payload yeniden açıldı.

| Ölçüm | Değer |
|---|---|
| Özgün arşiv SHA-256 | `e317153b93b4c6bfcdcf2c595a4690e2a687bffee90b982fda533a99b8474173` |
| Deneme arşivi SHA-256 | `65691dda9eef1846e9ce30d7218a638840e54055359b5637ac83739f13a4ad6c` |
| İkisinin de dosya boyutu | `18774013` |
| İmzalanan baytların SHA-256'sı (ikisi de) | `83e5cb9b9aecce3608cd5b575bfbefc1ca99235514c75e092b8b76f3900a70d9` |
| `ft.sig` içeriğinin SHA-256'sı (ikisi de) | `98145be17a6a553dea35e2e230671e3398315dbc62275106b999302c00275884` |
| İncelenen istemci SHA-256 | `0f32b9d9562dafce89be662014615e0cc288f042a3fcfbbd8c38271abcd690f5` |

## Oyun içi doğrulama bekliyor

Deneme kurulu durumdadır. Oyunu normal yoldan açıp bir karakterle giriş yaptıktan
sonra ESC menüsü kontrol edilmelidir. `KARAKTER`, `SOSYAL`, `Envanter`, `TAMAM`
gibi metinler görünmelidir. `loc:...` görülmesi başarı sayılmaz; o durumda diğer
yükleme katmanları ayrıca incelenmelidir. Kullanıcı sonucu bildirmeden manifestteki
`in_game_verified: false` değeri başarıya çevrilmeyecektir.

SWTOREuro'nun `Ğ ğ İ Ş ş` eksikleri bu çalışmada giderilmedi. Bu harflerin hatalı
görünmesiyle bütün metnin `loc:` olması ayrı gözlemlerdir. Tam çeviri, font ve
çeviri kalitesi çalışması bu küçük imza denemesinden sonra ele alınmalıdır.
