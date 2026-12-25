# YILDIZ Ders Otomasyonu v2.4.0

Yıldız Teknik Üniversitesi LMS üzerindeki ders bağlantılarını takip eden ve Zoom’u başlatan masaüstü uygulaması.

Uygulama ders saatinde Zoom’a açma isteği gönderir. Toplantıya kabul edildiğinizi veya yoklamanın işlendiğini doğrulayamaz.

## Programı yönetme

- Ders saatleri değiştiğinde veya LMS’ye telafi eklendiğinde **Derslerimi Getir** ile dersi yeniden seçin. Önizlemede eklenen, değişen ve kaldırılacak saatleri görürsünüz. Program yalnızca **Değişiklikleri uygula** ile güncellenir.
- **Çevrimdışı Prova**, örnek bir dersle bağlantı beklemeyi, Zoom bağlantısının dönüşümünü ve tekrar açma engelini sınar. Prova kendi geçici dosyalarını kullanır, LMS’ye bağlanmaz, Zoom’u açmaz ve Discord’a veya Telegram’a mesaj göndermez. Normal otomasyon çalışmayı sürdürür.

Mevcut haftalık programınızı kullanmaya devam edebilirsiniz. LMS’de tek bir gelecek tarihi görünen yeni saat, tek seferlik önerilir. Yalnızca yakın geçmişte görünen saatler haftalık önerilebilir. Önizlemedeki tekrar türlerini ve kaldırılacak saatleri onaylamadan önce kontrol edin. LMS boş ya da okunamayan bir yanıt verirse ilgili dersin kayıtları korunur.

## Ders takibi

- Uygulama, dersten 10 dakika önce başlayıp 5 dakika önce sona eren aralıkta bir kez LMS oturumunu, ders eşleşmesini ve standart konumlardaki Zoom kurulumunu kontrol eder. Sorun varsa arayüzde ve ayarlıysa Discord’da ve Telegram’da uyarı verir.
- Otomatik takip dersten 5 dakika önce, **Derse Gir** ise 15 dakika önce etkinleşir. İkisi de kayıtlı bitiş saatinde sona erer. Bitişi bilinmeyen eski derslerde başlangıçtan itibaren otomatik takip 45 dakika, elle açma 60 dakika sürer.
- Çakışmada önce başlayan ders, başlangıçlar aynıysa listedeki ilk ders önceliklidir. Bağlantı hâlâ bulunamamışsa ikinci ders kendi başlangıcında denenebilir. İlk ders için açma isteği gönderilmişse ikinci ders, ilk ders bittikten sonra hâlâ devam ediyorsa denenir. Birden fazla ders uygunken **Derse Gir** düğmesi hangi derse girmek istediğinizi sorar.
- **Ders sırasında bilgisayar uyumasın** seçeneği her açılışta kapalıdır. Açarsanız macOS ve Windows’ta dersten 10 dakika öncesinden otomatik takibin sonuna kadar bilgisayarın boşta kalınca uyumasını önlemeye çalışır. Uyuyan bilgisayarı uyandırmaz. Dizüstü bilgisayarın kapağını açık bırakın.
- Açık veya koyu görünüm işletim sisteminizin ayarını izler.

## Hesap ve bağlantı sorunları

- **Hesap** penceresindeki **Kaydet** düğmesi, bilgileri otomasyonun kullanımına alır. LMS girişi ilk istekte doğrulanır. Kasa kaydı başarısızsa uyarı gösterilir. Parolayı yeniden başlatınca tekrar girmeniz gerekebilir.
- Önceki sürümün yerel parola ve webhook kayıtları okunabilir. Bunları kasaya taşımak için giriş bilgilerini ve webhook ayarını ayrı ayrı yeniden kaydedin. Eski arşivler, yedekler ve loglar otomatik silinmez. Proje klasörünüzü kişisel dosyalarla birlikte paylaşmayın. Oturum çerezleri yerel önbellekte tutulur.
- Ağ ve sunucu hataları sonrasında otomasyon takip süresi içinde yeniden dener. Kesin giriş reddinde veya üç belirsiz giriş yanıtından sonra bilgiler kontrol edilip yeniden kaydedilene kadar giriş denemeleri durur.
- Boş program sonucu için saat eklenmez. Tanımlanamayan oturumlar ve doğrulanamayan Zoom adresleri otomatik açılmaz. Program numarası olmayan eski kayıtlarda ders adı benzersiz ve tam eşleşmelidir. Kısaltılmış adları olan dersleri listeden yeniden ekleyin.
- Zoom yanıt vermezse aynı ders tekrar otomatik açılmaz. Tarayıcı açıldığında onay gerekebilir. **Derse Gir** ile açma isteğini onaylayarak tekrarlayabilirsiniz. Kesin başlatma hatalarında otomasyon aynı oturumda en fazla üç kez dener.

## ⚡ Kurulum ve Çalıştırma

### Gereksinimler
1. **Python 3.8+** ([python.org](https://www.python.org/downloads/))
   - *Windows kullanıcıları:* Kurulumun ilk ekranındaki **"Add python.exe to PATH"** kutucuğunu mutlaka işaretleyin.
2. **Zoom Desktop** ([zoom.us/download](https://zoom.us/download))

### Başlatma

- **Windows:** `run_windows.bat` dosyasına çift tıklayın.
- **macOS:** `run_macos.command` dosyasına çift tıklayın.

*(Gerekli tüm sanal ortam ve paket kurulumları ilk çalıştırmada otomatik olarak yapılır.)*

---

## ⚙️ Önemli: Zoom Otomatik Katılım Ayarları

Mikrofon ve kameranın yanlışlıkla açılmasını önlemek için Zoom ayarlarınızı kontrol edin. Zoom güncellemesi, bekleme odası veya tarayıcı onayı ek işlem gerektirebilir.

**Zoom Desktop → Ayarlar (Settings) → Meetings & webinars (Toplantılar):**
- ✅ **Keep my camera off** (Derse girerken kameramı kapalı tut)
- ✅ **Keep my microphone muted** (Derse girerken mikrofonumu sessize al)
- ✅ **Automatically connect to computer audio** (Bilgisayar sesine otomatik bağlan — *tıklama beklemeden sese bağlar*)

![Zoom Otomatik Katılım Ayarları](assets/zoom_settings.png)

---

## 📖 Kullanım Rehberi

1. **Hesap** penceresine okul e-postanızı ve şifrenizi girip **Kaydet** düğmesine basın.
2. **Derslerimi Getir** ile derslerinizi seçin. **Seçilenleri Ekle** düğmesine basın ve önizlemeyi kontrol edip **Değişiklikleri uygula** ile kaydedin.
3. İsterseniz **Bildirimler** penceresinden Discord’u, Telegram’ı veya ikisini birden açın. Bağlantı bekleme, ders çakışması ve açma isteğinin sonucu gibi durumları buradan takip edebilirsiniz.
4. Uygulamayı açık, bilgisayarı uyanık ve internete bağlı bırakın.

---

### Telegram bildirimleri

1. Telegram’da **@BotFather**’a `/newbot` yazın, adımları tamamlayın ve verdiği token’ı **Bildirimler** penceresine yapıştırın.
2. Oluşturduğunuz botu açıp **Başlat**’a basın.
3. **Sohbeti Bul** düğmesine basın ve gösterilen hesabın sizin olduğunu onaylayın. **Test Et** ile deneyip **Kaydet**’e basın.

Token sistem parola kasasında saklanır. Token’ı bilen kişi botunuzu yönetebilir, bu yüzden paylaşmayın. Bot yalnızca bildirim gönderir, komut almaz.

---

## ❓ Sorun Giderme

| Sorun | Çözüm |
|---|---|
| **"Giriş başarısız"** | Kullanıcı adı veya şifrenizi kontrol edin. |
| **Mac'te izin hatası** | Terminal'de `chmod +x run_macos.command` komutunu çalıştırın. |
| **Windows'ta Microsoft Store açılıyor** | Python kurulu değil veya PATH'e eklenmemiş; kurarken "Add to PATH" işaretleyin. |
| **`No module named tkinter` (macOS)** | Homebrew kullanıyorsanız `brew install python-tk` çalıştırın. |
| **Zoom açılmıyor** | Bilgisayarınızda Zoom Desktop uygulamasının kurulu olduğunu doğrulayın. |
| **Bozuk sanal ortam (venv)** | macOS'ta `./run_macos.command --recreate-venv`, Windows'ta `run_windows.bat --recreate-venv` çalıştırın. |

---

## 📄 Lisans

Bu proje [MIT Lisansı](LICENSE) altında dağıtılmaktadır.
