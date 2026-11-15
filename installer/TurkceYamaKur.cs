// SWTOR Turkce Yama kurucusu.
//
// Cercevesiz bir pencerede afisi gosterir; sag tik menusunde iki secenek
// vardir: "Turkce Yama Kur" ve "Kapat". Pencere sol tusla suruklenir.
//
// Icinde oyunun dosyalari yoktur. Gomulu yama.bin, oyuncunun kendi uc
// arsivine uygulanacak degisiklikleri ve her arsivin ozgun / yamali SHA-256
// ozetini tasir (bicim: tools/make_installer_delta.py). Kurulum:
//
//   1. Oyun klasorunu bulur, oyunun kapali oldugunu dogrular.
//   2. Uc arsivin ucunu de ONCE kontrol eder. Biri bile ne ozgun ne yamali
//      ise -- yani oyun surumu bu yamanin yapildigi surum degilse -- hicbir
//      dosyaya dokunmadan durur.
//   3. Her arsiv icin: kopyasini cikarir, degisiklikleri uygular, sonucun
//      ozetini dogrular, ozgunu TurkceYama_Yedek klasorune tasir, yamaliyi
//      yerine koyar. Dogrulanmayan bir sonuc asla yerine konmaz.
//
// Derleme: tools/build_installer.py (Windows ile gelen csc.exe, .NET Framework 4).
// Sinama:  TurkceYamaKur.exe --sessiz --oyun <klasor>  (pencere acmaz, sonucu
//          <klasor>\TurkceYamaKur.log dosyasina yazar, cikis kodu 0 = basarili).

using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.Drawing;
using System.IO;
using System.Reflection;
using System.Security.Cryptography;
using System.Text;
using System.Threading;
using System.Windows.Forms;
using Microsoft.Win32;

namespace TurkceYama
{
    class Duzeltme
    {
        public long Konum;
        public int Uzunluk;
        public long VeriKonumu;   // yama.bin icindeki yeri
    }

    class Arsiv
    {
        public string GoreliYol;
        public byte[] OzgunOzet;
        public byte[] YamaliOzet;
        public long OzgunBoy;
        public long YamaliBoy;
        public List<Duzeltme> Duzeltmeler = new List<Duzeltme>();
    }

    class KurulumHatasi : Exception
    {
        public KurulumHatasi(string mesaj) : base(mesaj) { }
    }

    static class Kurucu
    {
        const string YedekKlasoru = "TurkceYama_Yedek";

        static Stream YamaAkisi()
        {
            Stream akis = Assembly.GetExecutingAssembly().GetManifestResourceStream("yama.bin");
            if (akis == null) throw new KurulumHatasi("Yama verisi programin icinde bulunamadi.");
            return akis;
        }

        public static List<Arsiv> YamayiOku(Stream akis)
        {
            BinaryReader oku = new BinaryReader(akis);
            if (Encoding.ASCII.GetString(oku.ReadBytes(8)) != "SWTRTR01")
                throw new KurulumHatasi("Yama verisi taninmiyor.");
            int adet = (int)oku.ReadUInt32();
            List<Arsiv> liste = new List<Arsiv>();
            for (int i = 0; i < adet; i++)
            {
                Arsiv a = new Arsiv();
                a.GoreliYol = Encoding.UTF8.GetString(oku.ReadBytes(oku.ReadUInt16()));
                a.OzgunOzet = oku.ReadBytes(32);
                a.YamaliOzet = oku.ReadBytes(32);
                a.OzgunBoy = (long)oku.ReadUInt64();
                a.YamaliBoy = (long)oku.ReadUInt64();
                int duzeltme = (int)oku.ReadUInt32();
                for (int j = 0; j < duzeltme; j++)
                {
                    Duzeltme d = new Duzeltme();
                    d.Konum = (long)oku.ReadUInt64();
                    d.Uzunluk = (int)oku.ReadUInt32();
                    d.VeriKonumu = akis.Position;
                    akis.Seek(d.Uzunluk, SeekOrigin.Current);
                    a.Duzeltmeler.Add(d);
                }
                liste.Add(a);
            }
            return liste;
        }

        static byte[] Ozet(string yol)
        {
            using (SHA256 sha = SHA256.Create())
            using (FileStream f = new FileStream(yol, FileMode.Open, FileAccess.Read, FileShare.Read, 1 << 20))
                return sha.ComputeHash(f);
        }

        static bool Ayni(byte[] a, byte[] b)
        {
            if (a.Length != b.Length) return false;
            for (int i = 0; i < a.Length; i++) if (a[i] != b[i]) return false;
            return true;
        }

        public static bool OyunKlasoruMu(string klasor)
        {
            return !string.IsNullOrEmpty(klasor)
                && File.Exists(Path.Combine(klasor, "Assets", "swtor_en-us_global_1.tor"))
                && File.Exists(Path.Combine(klasor, "swtor", "retailclient", "main_gfx_1.tor"));
        }

        public static string OyunuBul()
        {
            List<string> adaylar = new List<string>();
            // programin durdugu klasor ve ustleri: oyun klasorune konmus olabilir
            string yer = AppDomain.CurrentDomain.BaseDirectory;
            for (int i = 0; i < 4 && !string.IsNullOrEmpty(yer); i++)
            {
                adaylar.Add(yer);
                DirectoryInfo ust = Directory.GetParent(yer.TrimEnd('\\', '/'));
                yer = ust == null ? null : ust.FullName;
            }
            const string ad = @"steamapps\common\Star Wars - The Old Republic";
            try
            {
                object steam = Registry.GetValue(@"HKEY_CURRENT_USER\Software\Valve\Steam", "SteamPath", null);
                if (steam != null)
                {
                    string kok = steam.ToString().Replace('/', '\\');
                    adaylar.Add(Path.Combine(kok, ad));
                    string vdf = Path.Combine(kok, @"steamapps\libraryfolders.vdf");
                    if (File.Exists(vdf))
                        foreach (string satir in File.ReadAllLines(vdf))
                        {
                            string s = satir.Trim();
                            if (!s.StartsWith("\"path\"")) continue;
                            int son = s.LastIndexOf('"');
                            int bas = s.LastIndexOf('"', son - 1);
                            if (bas < 0 || son <= bas) continue;
                            adaylar.Add(Path.Combine(s.Substring(bas + 1, son - bas - 1).Replace(@"\\", @"\"), ad));
                        }
                }
            }
            catch (Exception) { /* kayit defteri okunamazsa elle sorulur */ }
            adaylar.Add(@"C:\Program Files (x86)\Electronic Arts\BioWare\Star Wars - The Old Republic");
            adaylar.Add(@"C:\Program Files (x86)\Steam\" + ad);
            foreach (string aday in adaylar) if (OyunKlasoruMu(aday)) return aday;
            return null;
        }

        static void OyunKapaliOlmali()
        {
            foreach (string ad in new string[] { "swtor", "launcher" })
                foreach (Process p in Process.GetProcessesByName(ad))
                {
                    // baska bir programin "launcher" adli sureci olabilir; yalniz oyununkine bak
                    string yol = null;
                    try { yol = p.MainModule.FileName; } catch (Exception) { }
                    if (ad == "swtor" || yol == null || yol.IndexOf("Old Republic", StringComparison.OrdinalIgnoreCase) >= 0)
                        throw new KurulumHatasi("Oyun ya da baslatici acik. Lutfen kapatip yeniden deneyin.");
                }
        }

        // Donus: kullaniciya gosterilecek ozet. Hata durumunda KurulumHatasi atar.
        public static string Kur(string oyun, Action<string> durum)
        {
            if (!OyunKlasoruMu(oyun))
                throw new KurulumHatasi("Bu klasorde Star Wars: The Old Republic bulunamadi.");
            OyunKapaliOlmali();

            using (Stream yama = YamaAkisi())
            {
                List<Arsiv> arsivler = YamayiOku(yama);

                // 1. Once hepsini tani: taninmayan tek bir dosya varsa hicbirine dokunma.
                List<Arsiv> yapilacak = new List<Arsiv>();
                foreach (Arsiv a in arsivler)
                {
                    string yol = Path.Combine(oyun, a.GoreliYol.Replace('/', '\\'));
                    if (!File.Exists(yol))
                        throw new KurulumHatasi("Oyun dosyasi eksik:\n" + a.GoreliYol);
                    durum("Kontrol ediliyor: " + Path.GetFileName(yol));
                    byte[] canli = Ozet(yol);
                    if (Ayni(canli, a.YamaliOzet)) continue;
                    if (!Ayni(canli, a.OzgunOzet))
                        throw new KurulumHatasi(
                            "Oyun surumu bu yamanin hazirlandigi surumle ayni degil:\n" + a.GoreliYol +
                            "\n\nHicbir dosya degistirilmedi. Oyun guncellenmis olabilir; yamanin yeni surumunu bekleyin " +
                            "ya da Steam'de dosya butunlugunu dogrulayip yeniden deneyin.");
                    yapilacak.Add(a);
                }
                if (yapilacak.Count == 0) return "Turkce yama zaten kurulu.";

                // 2. Yer var mi: her dosyanin bir kopyasi cikarilacak.
                long gereken = 0;
                foreach (Arsiv a in yapilacak) if (a.YamaliBoy > gereken) gereken = a.YamaliBoy;
                DriveInfo surucu = new DriveInfo(Path.GetPathRoot(Path.GetFullPath(oyun)));
                if (surucu.AvailableFreeSpace < gereken + (64L << 20))
                    throw new KurulumHatasi("Diskte yeterli bos alan yok (yaklasik " + (gereken >> 20) + " MB gerekiyor).");

                string yedek = Path.Combine(oyun, YedekKlasoru);
                Directory.CreateDirectory(yedek);

                // 3. Tek tek uygula.
                byte[] tampon = new byte[1 << 20];
                foreach (Arsiv a in yapilacak)
                {
                    string yol = Path.Combine(oyun, a.GoreliYol.Replace('/', '\\'));
                    string gecici = yol + ".turkce.tmp";
                    durum("Yamalaniyor: " + Path.GetFileName(yol));
                    try
                    {
                        File.Copy(yol, gecici, true);
                        using (FileStream f = new FileStream(gecici, FileMode.Open, FileAccess.ReadWrite, FileShare.None, 1 << 20))
                        {
                            f.SetLength(a.YamaliBoy);
                            foreach (Duzeltme d in a.Duzeltmeler)
                            {
                                yama.Seek(d.VeriKonumu, SeekOrigin.Begin);
                                f.Seek(d.Konum, SeekOrigin.Begin);
                                int kalan = d.Uzunluk;
                                while (kalan > 0)
                                {
                                    int okunan = yama.Read(tampon, 0, Math.Min(kalan, tampon.Length));
                                    if (okunan <= 0) throw new KurulumHatasi("Yama verisi eksik.");
                                    f.Write(tampon, 0, okunan);
                                    kalan -= okunan;
                                }
                            }
                        }
                        durum("Dogrulaniyor: " + Path.GetFileName(yol));
                        if (!Ayni(Ozet(gecici), a.YamaliOzet))
                            throw new KurulumHatasi("Yamali dosya dogrulanamadi:\n" + a.GoreliYol + "\n\nOzgun dosya yerinde birakildi.");
                        OyunKapaliOlmali();

                        // ozgunu sakla (daha once saklanmissa o kalir), yamaliyi yerine koy
                        string saklanan = Path.Combine(yedek, Path.GetFileName(yol) + ".orig");
                        if (File.Exists(saklanan)) File.Delete(yol);
                        else File.Move(yol, saklanan);
                        File.Move(gecici, yol);
                    }
                    finally
                    {
                        if (File.Exists(gecici)) try { File.Delete(gecici); } catch (Exception) { }
                    }
                }
                return "Turkce yama kuruldu.\n\nOzgun dosyalar su klasorde saklandi:\n" + yedek;
            }
        }
    }

    class Pencere : Form
    {
        readonly Label durumYazisi = new Label();
        Point tutus;
        bool calisiyor;

        public Pencere()
        {
            Image afis;
            using (Stream s = Assembly.GetExecutingAssembly().GetManifestResourceStream("afis.png"))
                afis = Image.FromStream(s);

            // ekrana sigmiyorsa oranini koruyarak kucult
            Rectangle ekran = Screen.PrimaryScreen.WorkingArea;
            double olcek = Math.Min(1.0, Math.Min((ekran.Height - 40) / (double)afis.Height, (ekran.Width - 40) / (double)afis.Width));
            ClientSize = new Size((int)(afis.Width * olcek), (int)(afis.Height * olcek));

            Text = "SWTOR Türkçe Yama";
            FormBorderStyle = FormBorderStyle.None;
            StartPosition = FormStartPosition.CenterScreen;
            BackgroundImage = afis;
            BackgroundImageLayout = ImageLayout.Stretch;
            DoubleBuffered = true;
            Icon = Icon.ExtractAssociatedIcon(Application.ExecutablePath);

            durumYazisi.AutoSize = false;
            durumYazisi.Dock = DockStyle.Bottom;
            durumYazisi.Height = 30;
            durumYazisi.TextAlign = ContentAlignment.MiddleCenter;
            durumYazisi.ForeColor = Color.White;
            durumYazisi.BackColor = Color.FromArgb(10, 14, 24);
            durumYazisi.Font = new Font("Segoe UI", 9.5f);
            durumYazisi.Visible = false;
            Controls.Add(durumYazisi);

            ContextMenuStrip menu = new ContextMenuStrip();
            menu.Items.Add("T\u00fcrk\u00e7e Yama Kur", null, delegate { KurulumuBaslat(); });
            menu.Items.Add("Kapat", null, delegate { Close(); });
            ContextMenuStrip = menu;

            MouseDown += delegate(object o, MouseEventArgs e) { if (e.Button == MouseButtons.Left) tutus = e.Location; };
            MouseMove += delegate(object o, MouseEventArgs e)
            {
                if (e.Button == MouseButtons.Left)
                    Location = new Point(Location.X + e.X - tutus.X, Location.Y + e.Y - tutus.Y);
            };
            KeyPreview = true;
            KeyDown += delegate(object o, KeyEventArgs e) { if (e.KeyCode == Keys.Escape && !calisiyor) Close(); };
            FormClosing += delegate(object o, FormClosingEventArgs e) { if (calisiyor) e.Cancel = true; };
        }

        void Durum(string metin)
        {
            if (InvokeRequired) { BeginInvoke(new Action<string>(Durum), metin); return; }
            durumYazisi.Text = Turkce(metin);
            durumYazisi.Visible = true;
        }

        void KurulumuBaslat()
        {
            if (calisiyor) return;
            string oyun = Kurucu.OyunuBul();
            if (oyun == null)
            {
                using (FolderBrowserDialog sec = new FolderBrowserDialog())
                {
                    sec.Description = "Star Wars: The Old Republic oyun klas\u00f6r\u00fcn\u00fc se\u00e7in";
                    sec.ShowNewFolderButton = false;
                    if (sec.ShowDialog(this) != DialogResult.OK) return;
                    oyun = sec.SelectedPath;
                }
            }
            calisiyor = true;
            ContextMenuStrip.Enabled = false;
            string hedef = oyun;
            Thread is_ = new Thread(delegate()
            {
                string sonuc; bool basarili = true;
                try { sonuc = Kurucu.Kur(hedef, Durum); }
                catch (KurulumHatasi h) { sonuc = h.Message; basarili = false; }
                catch (Exception h) { sonuc = "Beklenmeyen hata:\n" + h.Message + "\n\nYar\u0131m kalan bir dosya varsa yerine konmad\u0131."; basarili = false; }
                BeginInvoke(new Action(delegate
                {
                    calisiyor = false;
                    ContextMenuStrip.Enabled = true;
                    durumYazisi.Visible = false;
                    MessageBox.Show(this, Turkce(sonuc), "SWTOR T\u00fcrk\u00e7e Yama", MessageBoxButtons.OK,
                                    basarili ? MessageBoxIcon.Information : MessageBoxIcon.Warning);
                }));
            });
            is_.IsBackground = true;
            is_.Start();
        }

        // Kurucu'nun iletileri kaynak kodda ASCII tutuluyor (derleyicinin kod
        // sayfasindan bagimsiz olsun diye); ekrana cikarken Turkce yazima cevrilir.
        public static string Turkce(string s)
        {
            string[,] cift = {
                {"Turkce yama zaten kurulu.", "T\u00fcrk\u00e7e yama zaten kurulu."},
                {"Turkce yama kuruldu.", "T\u00fcrk\u00e7e yama kuruldu."},
                {"Ozgun dosyalar su klasorde saklandi:", "\u00d6zg\u00fcn dosyalar \u015fu klas\u00f6rde sakland\u0131:"},
                {"Oyun ya da baslatici acik. Lutfen kapatip yeniden deneyin.", "Oyun ya da ba\u015flat\u0131c\u0131 a\u00e7\u0131k. L\u00fctfen kapat\u0131p yeniden deneyin."},
                {"Bu klasorde Star Wars: The Old Republic bulunamadi.", "Bu klas\u00f6rde Star Wars: The Old Republic bulunamad\u0131."},
                {"Oyun dosyasi eksik:", "Oyun dosyas\u0131 eksik:"},
                {"Oyun surumu bu yamanin hazirlandigi surumle ayni degil:", "Oyun s\u00fcr\u00fcm\u00fc bu yaman\u0131n haz\u0131rland\u0131\u011f\u0131 s\u00fcr\u00fcmle ayn\u0131 de\u011fil:"},
                {"Hicbir dosya degistirilmedi. Oyun guncellenmis olabilir; yamanin yeni surumunu bekleyin ya da Steam'de dosya butunlugunu dogrulayip yeniden deneyin.",
                 "Hi\u00e7bir dosya de\u011fi\u015ftirilmedi. Oyun g\u00fcncellenmi\u015f olabilir; yaman\u0131n yeni s\u00fcr\u00fcm\u00fcn\u00fc bekleyin ya da Steam'de dosya b\u00fct\u00fcnl\u00fc\u011f\u00fcn\u00fc do\u011frulay\u0131p yeniden deneyin."},
                {"Diskte yeterli bos alan yok (yaklasik", "Diskte yeterli bo\u015f alan yok (yakla\u015f\u0131k"},
                {"MB gerekiyor).", "MB gerekiyor)."},
                {"Yamali dosya dogrulanamadi:", "Yamal\u0131 dosya do\u011frulanamad\u0131:"},
                {"Ozgun dosya yerinde birakildi.", "\u00d6zg\u00fcn dosya yerinde b\u0131rak\u0131ld\u0131."},
                {"Yama verisi programin icinde bulunamadi.", "Yama verisi program\u0131n i\u00e7inde bulunamad\u0131."},
                {"Yama verisi taninmiyor.", "Yama verisi tan\u0131nm\u0131yor."},
                {"Yama verisi eksik.", "Yama verisi eksik."},
                {"Kontrol ediliyor:", "Kontrol ediliyor:"},
                {"Yamalaniyor:", "Yamalan\u0131yor:"},
                {"Dogrulaniyor:", "Do\u011frulan\u0131yor:"}
            };
            for (int i = 0; i < cift.GetLength(0); i++) s = s.Replace(cift[i, 0], cift[i, 1]);
            return s;
        }
    }

    static class Program
    {
        [STAThread]
        static int Main(string[] args)
        {
            // --sessiz --oyun <klasor>: pencere acmadan kur, sonucu gunluge yaz
            string oyun = null; bool sessiz = false;
            for (int i = 0; i < args.Length; i++)
            {
                if (args[i] == "--sessiz") sessiz = true;
                if (args[i] == "--oyun" && i + 1 < args.Length) oyun = args[++i];
            }
            if (sessiz)
            {
                string gunluk = Path.Combine(oyun ?? ".", "TurkceYamaKur.log");
                try
                {
                    StringBuilder adimlar = new StringBuilder();
                    string sonuc = Kurucu.Kur(oyun, delegate(string s) { adimlar.AppendLine(s); });
                    File.WriteAllText(gunluk, adimlar + "SONUC: " + sonuc + "\r\n", Encoding.UTF8);
                    return 0;
                }
                catch (Exception h)
                {
                    try { File.WriteAllText(gunluk, "HATA: " + h.Message + "\r\n", Encoding.UTF8); } catch (Exception) { }
                    return 1;
                }
            }
            Application.EnableVisualStyles();
            Application.SetCompatibleTextRenderingDefault(false);
            Application.Run(new Pencere());
            return 0;
        }
    }
}
