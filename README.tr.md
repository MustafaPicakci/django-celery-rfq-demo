# Tek istek, 20 e-posta ve kimse beklemiyor

[English](README.md) | Türkçe

Bir alıcının çelik boruya ihtiyacı var ve 20 tedarikçiden fiyat istiyor. Her tedarikçiye e-posta gidiyor, tedarikçi fiyatını yazıyor, en iyi teklif seçiliyor.

Kulağa basit geliyor, ama böyle bir sistemde üç şey bozulur. Bu örnek her birini ve Django, Celery ve RabbitMQ ile nasıl çözüldüğünü gösteriyor.

![Demo ekranı: e-postaları kuyruksuz ve kuyrukla göndermek, son tarihte kapatmak ve iki işçiyi çökertmek](docs/demo-tr.gif)

## Üç sorun

| Sorun | Çözüm |
|---|---|
| **Alıcı beklemek zorunda kalıyor.** Site 20 e-postayı tek tek gönderiyor, sonuncusu gidene kadar sayfa yükleniyor. | Site kuyruğa 20 küçük iş bırakıp hemen cevap veriyor. E-postaları arka planda işçi denen programlar gönderiyor. **Bekleme 6,4 saniyeden 0,1 saniyeye indi.** |
| **Bazı tedarikçiler hiç cevap vermiyor.** Fiyatların ne zaman karşılaştırılacağına birinin karar vermesi gerekiyor. | Son cevap gelince karşılaştırma başlıyor. Eksik varsa, her dakika çalışan bir iş son tarihte isteği kapatıyor. |
| **İşçi gönderirken çöküyor.** E-postanın gidip gitmediğini kimse bilemiyor, yeniden göndermek tedarikçiye aynı e-postayı iki kez ulaştırabilir. | Her e-posta gönderilmeden önce işaretleniyor. Yarım kalan asla kendiliğinden tekrarlanmıyor. Listeye konuyor, kararı bir insan veriyor. |

Süreler bir dizüstü bilgisayarda ölçüldü. Gerçek bir e-posta servisinin yerini tutsun diye e-posta başına 0,3 saniye gecikme eklendi.

## Dene

Docker gerekir.

```bash
cp .env.example .env
docker compose up -d --build --scale worker=3
```

**http://localhost:8000** adresini aç ve düğmelere bas. Sayfa her adımı olurken anlatıyor. Sağ üstten Türkçeye geçebilirsin.

Gerçek e-posta gönderilmez. Bütün mesajlar **http://localhost:8025** adresindeki test posta kutusuna düşer. Onu ikinci bir pencerede demonun yanına aç ve izle:

- **Kuyruksuz** gönderince e-postalar tek tek düşer, alıcı bu sırada bekler.
- **Kuyrukla** gönderince 20 e-posta bir saniye kadar içinde gelir, alıcı ise cevabını çoktan almıştır.
- **Çökmeden sonra** demo ekranı durumu belirsiz iki e-postaya bağlantı verir. Biri posta kutusundadır, diğeri değildir. Hangisinin yeniden gideceğine sen karar verirsin.

Her şeyi kaldırmak için `docker compose down` çalıştır.

## Nasıl çalışıyor

```mermaid
flowchart LR
    Buyer([Alıcı]) -->|"1. fiyat ister"| Web[Django sitesi]
    Web -->|"2. hemen cevap verir"| Buyer
    Web -->|"3. 20 iş"| Queue[(RabbitMQ kuyruğu)]
    Queue --> W1[İşçi 1]
    Queue --> W2[İşçi 2]
    Queue --> W3[İşçi 3]
    W1 & W2 & W3 -->|"4. e-postalar"| Suppliers([20 tedarikçi])
    Suppliers -->|"5. fiyatlar"| Web
```

Son fiyat gelince ya da süre dolunca kuyruğa bir iş daha bırakılır. Bir işçi onu alır, fiyatları karşılaştırır ve en iyi teklifi kaydeder.

Her adım PostgreSQL'e kaydedilir. Tedarikçilerin cevabı günler sürebilir, ama hiçbir programın o süre boyunca ayakta kalması gerekmez.

### Tek bir e-postanın başına gelenler

```mermaid
stateDiagram-v2
    state "Kuyrukta" as queue
    state "Gönderiliyor" as sending
    state "Gitti" as sent
    state "Cevap verdi" as replied
    state "Kontrol et" as check
    [*] --> queue
    queue --> sending: bir işçi işaretler
    sending --> sent: e-posta çıktı
    sent --> replied: tedarikçi fiyat yazar
    sending --> check: işçi çöktü
    check --> queue: bir insan yeniden gönderir
    check --> replied: tedarikçi fiyat yazar
```

"Gönderiliyor" işaretini yalnızca bir işçi koyabilir. İş ikinci bir işçiye ulaşırsa o işçi işareti görür ve durur.

## Bozarak denendi

120 e-posta gönderilirken işçileri, RabbitMQ'yu ve PostgreSQL'i birçok kez zorla kapattım.

| Kapatılan | Sonuç |
|---|---|
| Üç işçinin hepsi birden | Hiçbir e-posta kendiliğinden iki kez gitmedi. 2 ile 12 arasında e-posta kontrol listesine düştü |
| RabbitMQ | 120'si de ulaştı, her biri bir kez |
| PostgreSQL | Hiçbir e-posta kendiliğinden iki kez gitmedi. En fazla bir tanesi kontrol listesine düştü |
| E-posta sunucusu | Geri gelince kuyrukta bekleyenler gitti. O anda gönderilmekte olan 12 e-posta kontrol listesine düştü |

Alıcı isteği gönderdiğinde RabbitMQ kapalıysa istek yine kaydedilir, e-postalar sonra gider.

Testler ayrıca sekiz işçiye veya kişiye aynı şeyi aynı anda yaptırır: bir e-postayı almak, son fiyatı göndermek, isteği kapatmak, e-postayı yeniden göndermek ya da isteği iki kez göndermek. Her seferinde yalnızca biri başarılı olur. Son durum için `POST /rfqs` isteğine bir `Idempotency-Key` başlığı ekle.

## Kodda nereye bakmalı

| Dosya | İçerik |
|---|---|
| `rfq/services.py` | Kurallar: bir kez gönderme, fiyatları kaydetme, en iyi teklifi seçme |
| `rfq/tasks.py` | Celery işleri, yeniden denemeler ve zamanlanmış işler |
| `rfq/views.py` | HTTP adresleri |
| `rfq/demo.py`, `rfq/demo.html` | Demo ekranı. Kodun geri kalanı bunları kullanmaz |
| `config/settings.py` | Celery ve RabbitMQ ayarları |

Daha çok işçi için kod değişmez: `--scale worker=3` aynı kuyrukları paylaşan üç işçi başlatır. E-postaların ayrı bir kuyruğu var, yani büyük bir gönderime ayrı işçiler verilebilir ve diğer işler onu beklemez.

Testleri çalıştırmak için:

```bash
docker compose exec web python manage.py test
```

Bu bir örnektir: giriş ekranı yok, `.env.example` içindeki şifreler yalnızca yerel kullanım içindir.
