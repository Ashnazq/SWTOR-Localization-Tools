# Türkçe font desteği — 3 Kasım 2026

## Güncel sürüm: özgün harf gövdeleri

İlk sürüm oyun içinde çalıştı ancak kullanıcı, eklenen harflerin ince kaldığını
bildirdi. İkinci sürüm kuruldu: `Ş/ş` için fontun kendi `S/s` gövdesi ve
`Ç/ç` çengeli; `İ` için kendi `I` gövdesi ve `i` noktası kullanılır. `Ğ/ğ`
fontun kendi `G/g` gövdesine breve eklenerek oluşturulur; yalnız breve çizimi
Franklin Gothic'ten gelir. Breve italik biçimlerde eğilir. Bütün yeni harfler
kendi temel harfinin ilerleme mesafesini kullanır.

Bu nedenle kalınlık, boyut ve italik gövde artık özgün fontla aynıdır.
Geometri doğrulayıcısı, yeni gliflerin ilk konturlarının temel harflerle tam
aynı olduğunu ve mevcut gliflerin değişmediğini denetler. `glyph_geometry.py`
özgün kenar komutlarını son bitlerine kadar koruyup aksan komutlarını ekler.

Güncel font arşivi SHA-256:
`a1c9dc951c7906832ba2d0393656c9f269dffabb0fccb3eac8ea1fcd54460a0a`.
GFX boyutu 1674629; sıkıştırılmış çerçeve 659880; dolgu 521 bayttır.
İmzalı `csize=660401` ve dosya tablosu korunmuştur; RSA doğrulaması geçer.
Önizleme `out/turkce_font_onizleme.png` dosyasındadır. Yeni sürümün oyun içi
görünümü yeniden başlatma sonrası kullanıcı doğrulamasını bekler.

Test: `python TurkceYama\tools\test_font_geometry.py`.

## İlk sürümün tarihsel notları

Kullanıcının paylaştığı beş oyun görüntüsü, 110 dizgelik denemenin oyun içinde
çalıştığını doğruladı. `Savaş`, `Görev Günlüğü`, `KEŞFET`, `SİSTEM` gibi
metinlerdeki kayıp harfler, gömülü fontlardaki eksik Unicode glifleriyle örtüşüyor.

`swtor_main_gfx_assets_1.tor` içindeki `swtor_fonts` kütüphanesi güncellendi:

- SWTOREuro'nun dört biçimine `Ğ ğ İ Ş ş` eklendi.
- Atkinson Hyperlegible'ın dört biçimine `İ` eklendi.
- Toplam 24 yeni glif eklendi. Bu sekiz fontta `ĞğİıŞşÇçÖöÜü` kapsamı tam.
- Yeni gliflerin şekilleri, karakter ilerleme mesafeleri ve sınır kutuları
  oyunun mevcut Franklin Gothic Book / Demi fontlarından alındı. Yeni glifler
  bu fontların görünümünü taşır; italik çeşitlemelerde yeni glifler dik kalır.
- Eski gliflerin şekilleri ve ölçüleri birebir korundu. Kod tabloları Unicode
  sırasına göre yeniden kuruldu; kerning ve font ölçüleri korundu.

Biçim uygulaması [Adobe SWF DefineFont3 tanımına](https://www.flashrealtime.com/content/dam/Adobe/en/devnet/swf/pdf/swf_file_format_spec_v10.pdf)
dayanır. Özgün 16 fontun tamamında çöz–yeniden kur turu bayt bayt aynı sonucu
verdi. Son dosyadaki 5262 glifin SHAPE komutları hatasız okundu. Gerçek glif
verisinden çizilen önizleme `out/turkce_font_onizleme.png` dosyasındadır.

Font kütüphanesi 1672765 bayttır. Zstandard seviye 19 ile 659241 bayta iner;
1160 bayt geçerli skippable frame ile özgün `csize=660401` korunur.
Arşivde yalnız font bloğu ve imzaya dahil olmayan `usize` alanı değişir.
Hedef dışındaki bütün baytlar akış halinde özgün yedekle karşılaştırıldı.
İmzalanan 2065998 bayt ve `ft.sig` aynıdır; RSA doğrulaması başarılıdır.

| Dosya | SHA-256 |
|---|---|
| Özgün font arşivi / yedek | `637c1ce0afe19cd92dd6603e9167a8506e343a09edf4038451342fdf5da844ed` |
| Türkçe font arşivi | `ecc4fde6828f145be608e21482e91fa7cf45d6d372db36ab89966db98b5c9676` |

`tools/font_patch.py` kopyada oluşturur. `--apply` doğrulanmış sürümü uygular,
`--check` mevcut dosyayı kontrol eder, `--restore` özgün font arşivine döner.
`TURKCE_FONT_UYGULA.bat` uygulama kısayoludur. `GERI_AL.bat` artık hem fontu
hem metin denemesini geri alır. Oyun ve launcher açıkken dosya değiştirilmez;
tanınmayan bir oyun güncellemesinin üzerine yazılmaz.

Özgün 762 MB font arşivi `backup/swtor_main_gfx_assets_1.tor.orig` altında
korunmaktadır. Önceki Türkçe metin yaması değişmedi. Fontun oyunda yeniden
başlatma sonrası görünümü kullanıcı tarafından henüz doğrulanmadı.
