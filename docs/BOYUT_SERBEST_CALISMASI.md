# Sıkıştırılmış boyut sınırını aşan deneme — 3 Kasım 2026

**Durum:** Arşiv kopyasında boyut büyütme, mevcut RSA imzasıyla birlikte doğrulandı.
Ardından bu yöntemle Derrin Weller denemesi kuruldu; kullanıcı oyun içinde
denediğini ve sorun görmediğini bildirdi. Derrin konuşma bloğu 2.809 → 3.434
bayta, görev tablosu 1.077.342 → 1.465.557 bayta büyüdü. Çevrilmeyen kısımlar
İngilizce kaldı. Doğrulama kullanıcının denediği bölümle sınırlıdır; bütün oyun
veya bütün konuşma dalları için test kapsamı iddiası değildir.
Ayrıntılar: [DERRIN_DENEMESI.md](DERRIN_DENEMESI.md).

Aşağıdaki ilk deney, ayrı dosyada hazırlanan Syo prototipini belgeler.

## Bulgu

Önceki raporun "boyut değişirse geçerli imza korunamaz" sonucu eksikti.
İstemci RSA ile dosya tablosunun Jenkins lookup3 özetini doğruluyor. RSA özel
anahtarını bulmak gerekmiyor: değiştirilmiş tabloya aynı lookup3 özeti
verilebiliyor. Bu bir yeni imza üretimi değil; imzalanan özetin çakışması.

Bob Jenkins'in birincil kaynak kodu da karıştırmanın tersine çevrilebilir
olduğunu ve algoritmanın kriptografi için kullanılmaması gerektiğini açıklar:
https://burtleburtle.net/bob/c/lookup3.c

Arşivdeki 23 boş tablo yuvasının dördüne kullanılmayan birer dosya kaydı
eklendi. Her biri bir baytlık veri ve normal 36 baytlık metadata içeriyor.
Son kaydın SH/PH/CRC alanları, özet tamponunda hizalı 12 bayt oluşturuyor.
lookup3 karıştırma adımları tersine çevrilerek bu alanlar hesaplanıyor.
Sonuç, gerçek kayıtlarla aynı sıralama kurallarına uymalı; ad çakışmaları
ve ft.sig'nin yarım hash eşleşmeleri reddediliyor.

İstemci adresleri: `0x1407c34d0` doğrulama, `0x1407c4c90` tablo izdüşümü,
`0x1407c4c70` sıralama, `0x1409c05d0` lookup3. Analiz edilen istemci SHA-256:
`0f32b9d9562dafce89be662014615e0cc288f042a3fcfbbd8c38271abcd690f5`.
İstemci dosyası değiştirilmedi.

## Gerçek arşiv deneyi

- Kaynak: düzeltilmiş Tython/Syo Türkçe denemesi; SHA-256
  `cea07f9d7b4b210b901c19dc7cf02afc4f4f796a37cdebd2750283efb62fdd3a`.
- Syo konuşma bloğu: **7.326 → 8.875 bayt** sıkıştırılmış uzunluk.
- Sıkıştırılmamış STB ve bütün çeviriler birebir aynı; farklı sıkıştırma
  seviyesi, eski sınırın fiilen aşıldığı kontrollü bir deney sağlıyor.
- Yeni boyut alanı tabloya yazıldı; yeni veri arşiv sonuna taşındı.
- Dosya sayısı: 5.977 → 5.981. Bütün dosyalar açılıp kaynakla karşılaştırıldı.
- İmzalı tablo baytları değişti; 64 bit özet aynı: `261984ab5410277f`.
- Orijinal `ft.sig` birebir korundu; açık anahtarla RSA doğrulaması geçti.
- Aralık çakışması yok; orijinalde bulunan 99 eski metadata hash uyuşmazlığına
  yeni bir uyuşmazlık eklenmedi.
- Çıktı: `out/boyut_serbest_deneme.tor`, SHA-256
  `c821cd17005fe9d1b1a1112914656123bd43c4c376a2586ba059485a8e8e22bd`.
- Ayrıntılı makine raporu: `out/boyut_serbest_deneme.json`.
- Yeni ters dönüş/özet çakışması/gerçek arşiv büyütme/tek bit bozma testleri
  ile mevcut imza, bağlam, konuşma ve font testleri birlikte geçti:
  **39 test ve 38 alt test**. Tek bitlik sonradan tablo değişikliği yeniden
  özet uyuşmazlığına yol açıyor; doğrulama hatalarını kabul eden bir kestirme yok.

## Oyun içi kontrol

1. Oyunu ve launcher'ı kapat.
2. `BOYUT_SERBEST_DENEME_UYGULA.bat` dosyasını çalıştır. Araç beklenmeyen
   sürümün üzerine yazmaz; oyun açıksa işlemi durdurur.
3. Oyunu normal yoldan aç; karakter seçimi ve Türkçe menülerin geldiğini kontrol et.
   `loc:...` yer tutucuları çıkmamalı.
4. Mümkünse başlangıçtaki Syo/Yuon konuşmasını aç. Türkçe altyazıların ve
   seçeneklerin görünmesi, büyüyen STB'nin gerçek istemcide okunduğunu doğrular.
   Daha önce tamamladıysan bu kontrol için yeni karakter kullanılabilir;
   mevcut görev ilerleyişini değiştiren bir işlem yapılmadı.
5. Sorun olursa oyunu kapatıp `BOYUT_SERBEST_DENEME_GERI_AL.bat` çalıştır;
   önceki çalışan Syo denemesine döner. `GERI_AL.bat` da yeni katmanı tanır.

Bu kontrollü denemede metin değişmediği için daha uzun altyazı görmeyi bekleme.
Doğruladığımız değişiklik, arşivin gerçekten daha büyük bir bloğu okuyabilmesi.

## Çeviri hattı

`tools/unrestricted_patch.py` içindeki `build_archive(source, output,
replacements, level=19)` tam STB içeriklerini kabul eder. Sıkıştırılmış boyutu
orijinal bütçeyle sınırlamaz; gerçek uzunluğu ve konumu yeniden yazar, dört
denge kaydını hesaplar ve bütün arşivi doğrular. Her yeni derleme, dört denge
kaydı eklenmemiş temel arşivden ve bütün istenen çevirilerden yapılmalıdır.

Bu uygulama mevcut İngilizce arşivin kayıt sayısı/hizalaması ve son hash
aralığı için hazırlanmıştır; başka arşivler veya güncellemeler otomatik olarak
destekleniyor sayılmaz. Veri boyutları biçimin 32 bit alanlarına sığmalıdır.
Ekrana sığma, altyazı süresi, yer tutucular ve bağlam doğruluğu ayrı kalite
kontrolleridir. Eski sıkıştırma bütçesi nedeniyle anlam kısaltma gereği,
oyun içi deneme de geçerse bu paketleme hattından kaldırılabilir.
