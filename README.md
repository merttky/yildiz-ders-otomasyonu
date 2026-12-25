# YILDIZ Ders Otomasyonu v2.1.0

Yıldız Teknik Üniversitesi LMS üzerindeki ders bağlantılarını takip eden ve Zoom’u başlatan masaüstü uygulaması.

Selenium gerektirmez. Üniversitenin LMS hizmetinden aldığı ders saatlerine göre Zoom’u başlatır.

---

## 🚀 Özellikler

- **Tarayıcısız & Hafif:** Selenium gerektirmez, doğrudan hafif HTTP API kullanır; arka planda sessizce ve minimum kaynakla çalışır.
- **Otomatik Ders Çekme:** "Derslerimi Getir" butonuyla seçtiğiniz derslerin bulunan saatlerini programa ekler. Değişen veya eski saatleri listeden kontrol edip silin.
- **Ders takibi** Ders saatinde uygun oturumu bulup Zoom’a açma isteği gönderir. Toplantıya kabul ve yoklama doğrulanamaz.
- **Canlı Durum Göstergesi:** Arka plandaki durumu ve sıradaki dersi arayüzde anlık gösterir.
- **Discord Bildirimleri (Opsiyonel):** Bağlantı beklenirken, açma isteği gönderildiğinde veya işlem başarısız olduğunda bildirim gönderir.
- **Güvenli:** Yeni parolalar ve Discord webhook adresleri işletim sisteminin kasasına (Keychain / Credential Manager) kaydedilir.

---

## v2.1 kullanım notları

- **Bilgileri Kaydet** düğmesi, formdaki bilgileri otomasyonun kullanımına alır. LMS girişi ilk istekte doğrulanır. Kasa kaydı başarısızsa uyarı gösterilir. Parolayı yeniden başlatınca tekrar girmeniz gerekebilir.
- Önceki sürümün yerel parola ve webhook kayıtları okunabilir. Bunları kasaya taşımak için giriş bilgilerini ve webhook ayarını ayrı ayrı yeniden kaydedin. Eski arşivler, yedekler ve loglar otomatik silinmez. Proje klasörünüzü kişisel dosyalarla birlikte paylaşmayın. Oturum çerezleri yerel önbellekte tutulur.
- Ağ ve sunucu hataları sonrasında otomasyon takip süresi içinde yeniden dener. Kesin giriş reddinde veya üç belirsiz giriş yanıtından sonra bilgiler kontrol edilip yeniden kaydedilene kadar giriş denemeleri durur.
- Otomatik takip dersten 5 dakika önce başlar ve başlangıçtan 45 dakika sonra sona erer. Boş program sonucu için saat eklenmez. Tanımlanamayan oturumlar ve doğrulanamayan Zoom adresleri otomatik açılmaz. Program numarası olmayan eski kayıtlarda ders adı benzersiz ve tam eşleşmelidir. Kısaltılmış adları olan dersleri listeden yeniden ekleyin.
- Zoom yanıt vermezse aynı ders tekrar otomatik açılmaz. Tarayıcı açıldığında onay gerekebilir. **Şimdi Derse Gir** ile açma isteğini onaylayarak tekrarlayabilirsiniz. Kesin başlatma hatalarında otomasyon aynı oturumda en fazla üç kez dener.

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

1. **Giriş Bilgileri:**  
   Okul e-postanızı (`ogrenci@std.yildiz.edu.tr`) ve şifrenizi girip **"Bilgileri Kaydet"** butonuna basın.
2. **Dersleri Ekleme:**  
   **"Derslerimi Getir (API)"** butonuna tıklayın, gelen listeden derslerinizi seçip **"Seçilenleri Ekle"** deyin. Günler ve saatler otomatik eklenir.
3. **Otomasyon:**  
   Uygulamayı açık bırakmanız yeterlidir. Ders saatinde Zoom otomatik başlatılır. *(Önemli: Bilgisayarınızın uykuya geçmesini engelleyin, aksi halde ders saatinde kaçırılır.)*
4. **Anlık Katılım:**  
   **"Şimdi Derse Gir"** düğmesi, dersten 15 dakika önce başlayıp ders başlangıcından 60 dakika sonrasına kadar en yakın dersin bağlantısını arar.
5. **Discord Bildirimi (İsteğe Bağlı):**  
   **"Ayarlar (Webhook)"** sekmesinden Discord Webhook adresinizi ekleyerek ders durumlarını telefonunuza bildirim olarak alabilirsiniz.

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
