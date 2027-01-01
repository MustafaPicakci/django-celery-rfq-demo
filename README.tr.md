# Django, Celery ve RabbitMQ ile arka plan işleri

[English](README.md) | Türkçe

Yavaş işleri web isteğinin dışına taşımayı gösteren küçük bir örnek. Alıcı bir teklif isteği oluşturur, her tedarikçiye e-posta gider, gelen teklifler tek bir özette birleşir.

```text
İstek oluştur  →  e-postaları gönder  →  teklifleri topla  →  teklifleri birleştir
web isteği        işçiler                web isteği           işçi
```

## Sonuç

Bir dizüstü bilgisayarda 20 tedarikçi, üç işçi ve e-posta başına 0,3 saniyelik yapay gecikmeyle ölçüldü:

| | Kullanıcının beklediği süre |
|---|---|
| E-postalar web isteğinin içinde gönderilince | 6,36 sn |
| E-postalar RabbitMQ üzerinden gönderilince | 0,09 sn |

20 e-postanın hepsi arka planda 0,81 saniyede gitti.

## Çalıştır

Docker gerekir.

```bash
cp .env.example .env
docker compose up -d --build --scale worker=3
docker compose exec web python manage.py demo
```

Gerçek e-posta gönderilmez. Mesajları http://localhost:8025 adresinde görebilirsin.

Her şeyi kaldırmak için `docker compose down` çalıştır.

## Bir şey bozulunca ne olur

| Sorun | Sonuç |
|---|---|
| İşçi, e-postayı göndermeden önce çöker | RabbitMQ işi başka bir işçiye verir |
| İşçi, e-postayı gönderirken çöker | E-posta yeniden gönderilmez, birinin kontrol etmesi için listelenir |
| Aynı iş iki kez çalışır | İkincisi birincinin işaretini görür ve durur |
| E-posta sunucusu kapalıdır | İş, her seferinde daha uzun bekleyerek yeniden denenir |
| RabbitMQ kapalıdır | Teklif isteği yine kaydedilir, e-postaları sonra gider |
| E-posta gittiği anda veritabanı çöker | İşçi bekler ve sonucu kaydeder |
| Bazı tedarikçiler cevap vermez | İstek, son tarihinde eldeki tekliflerle kapanır |

120 e-posta gönderilirken işçileri, RabbitMQ'yu ve PostgreSQL'i birçok kez zorla kapattım. Sistem hiçbir e-postayı kendiliğinden iki kez göndermedi. Üç işçi birden ölünce 2 ile 12 arasında e-posta kontrol listesine düştü.

### Bazı e-postaları neden bir insan kontrol ediyor

E-postayı göndermek ve "gitti" diye kaydetmek iki ayrı adım. İşçi bu ikisinin arasında çökerse e-postanın gidip gitmediği bizim taraftan anlaşılamaz. Bu yüzden her e-posta önce "gönderiliyor" diye işaretlenir ve yarım kalan bir e-posta asla kendiliğinden yeniden gönderilmez.

`GET /rfqs/<id>` bu tedarikçileri `unconfirmed` altında listeler. E-postayı, e-posta sağlayıcında `Message-ID` değeriyle ara, sonra yalnızca almamış olanlara yeniden gönder:

```bash
curl -X POST http://localhost:8000/rfqs/1/resend -d '{"suppliers": ["supplier1@example.com"]}'
```

Bir tedarikçi teklif verirse e-postası ulaşmış demektir ve listeden çıkar.

## Nasıl kurulu

- **Kod değişmeden daha çok işçi.** İşçiler aynı kuyrukları paylaşır. `--scale worker=3` üç işçi başlatır.
- **Ayrı kuyruklar.** E-postaların kendi kuyruğu var, yani büyük bir gönderime ayrı işçiler verilebilir.
- **Zamanlanmış işler.** Celery Beat her dakika süresi dolan istekleri kapatır ve gitmemiş e-postaları arar.
- **Akışın durumu PostgreSQL'de durur.** Tedarikçinin cevabı günler sürebilir, bu yüzden hiçbir iş onu beklemez. Son adımı, son gelen teklif ya da son tarih başlatır.

| Dosya | İçerik |
|---|---|
| `rfq/services.py` | İş kuralları, içinde Celery kodu yok |
| `rfq/tasks.py` | Celery işleri, yeniden denemeler ve zamanlanmış işler |
| `rfq/views.py` | HTTP adresleri |
| `config/settings.py` | Celery ve RabbitMQ ayarları |

## Testler

```bash
docker compose exec web python manage.py test
```

Testler gerçek bir PostgreSQL veritabanı kullanır. Bazıları aynı anda birden çok veritabanı bağlantısı çalıştırır.

Bu bir örnektir: API'de giriş yok, `.env.example` içindeki şifreler yalnızca yerel kullanım içindir.
