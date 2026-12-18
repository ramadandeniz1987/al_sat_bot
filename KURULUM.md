# Binance Vadeli Bot: kurulum

## Render
1. GitHub'da **Private** depo açın, bu klasörün **içindekileri** yükleyin (`templates` klasörü dahil).
   Eski depodaki dosyaları silip bunları yükleyin; aynı depoyu kullanırsanız Render'daki Blueprint
   `render.yaml` değişince servisi günceller (ad değiştiği için yeni servis açabilir, eskisini silin).
2. render.com → New → Blueprint → depoyu seçin.
3. `PANEL_PASSWORD`: en az 10 karakter. Binance anahtar alanlarına şimdilik `yok` yazın.
4. Ücretli plan (yaklaşık 7 $/ay + disk). Servis Live olunca adresi açın.

İlk açılış **deneme modudur**: gerçek emir göndermez, sanal pozisyon açar.

## Canlıya geçiş (en az 1-2 hafta denemeden sonra)
1. Binance → Vadeli İşlemler → Tercihler: **Pozisyon modu: Tek yönlü (One-way)**.
2. Binance → API Management: yeni anahtar. İzinler: **Enable Futures** (okuma ve işlem).
   **Para çekme izni vermeyin.** IP kısıtına Render servisinin çıkış (Outbound) IP'lerini yazın.
3. Render → Environment: `BINANCE_API_KEY`, `BINANCE_API_SECRET`, `LIVE_TRADING=true`.
4. Panelde kırmızı "CANLI: GERÇEK PARA" yazmalı. **Teminatı en küçük tutarda ve 1x-2x kaldıraçla** başlatın.
   İlk işlemde Binance uygulamasından kontrol edin: pozisyon izole mi, **zarar durdur emri (Conditional/TP-SL) görünüyor mu**.

## Bot ne yapar
- **Tarayıcı:** Seçtiğiniz hacmin üstündeki USDT vadeli sözleşmelerde en çok düşen ve yükselen coinleri,
  ayrıca kısa sürede ani pump/dump yapanları bulur.
- **Ters yönlü strateji:** Düşen/dump coinlerde **dip** sinyali arar (long), yükselen/pump coinlerde **tepe** sinyali arar (short).
- **Sinyal:** Seçtiğiniz indikatörler **COIN/BTC oran grafiğine** uygulanır (isterseniz coinin USDT grafiği de onaylar).
  Her kapanan mumda bir kez bakılır.
- **BTC koruması:** BTC belirlediğiniz sürede belirlediğiniz yüzdeden fazla düşerse long'lar kapanır ve bekleme süresince
  long açılmaz; yükselirse short'lar için aynısı olur.
- **Koruma emirleri:** Zarar durdur ve kâr al emri pozisyon açılır açılmaz borsaya konur ve doğrulanır. Doğrulanamazsa
  pozisyon kapatılır ve bot durur. (Binance bu emirleri 9 Aralık 2025'ten beri ayrı uçtan kabul eder; bot ona göre yazıldı.)
- En çok pozisyon sayısı, günlük zarar sınırı ve zorunlu zarar durdur vardır.

## Bilmeniz gerekenler
- **Gerçek Binance bağlantısı test edilmedi.** Yalnızca sahte borsayla test edildi. Bu yüzden canlıya geçmeden önce deneme modunda
  panelin veri çektiğini (BTC fiyatı ve aday listesi dolması) görün. Sunucu konumundan Binance 451 hatası verirse panelde
  "Hata" olarak görünür; o zaman Render bölgesini değiştirmek gerekir.
- Ters yönlü işlem sert trendlerde zarar ettirir: düşen coin düşmeye devam edebilir. Backtest yapılmadı, kâr garantisi yoktur.
- Ani pump/dump ve küçük coinlerde kayma (slippage) yüksek olabilir. Asgari hacim ayarını düşük tutmayın.
- **Durdur** pozisyonu kapatmaz, borsadaki stop emirleri yerinde kalır. Kapatmak için **Tüm pozisyonları kapat**.
- Botun yanında aynı coinlerde elle işlem yapmayın.
- "Tahmini" yazan kapanışlar borsadaki stop'un çalıştığı durumlardır; K/Z anlık fiyattan hesaplanır, fonlama ücreti dahil değildir.
- Emir sonucu belirsiz kalırsa bot durur. Binance'i kontrol edip **Kaydı sıfırla**'ya basın.
- Anahtarları kimseyle paylaşmayın, GitHub'a yazmayın.
