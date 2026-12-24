// SIDAI Agent Tray - Native Windows System Tray Companion (zero external deps).
using System;
using System.Diagnostics;
using System.Drawing;
using System.Drawing.Drawing2D;
using System.IO;
using System.Reflection;
using System.Security.Principal;
using System.ServiceProcess;
using System.Text.RegularExpressions;
using System.Threading;
using System.Windows.Forms;

[assembly: AssemblyTitle("SIDAI Agent Tray")]
[assembly: AssemblyDescription("System tray controller for SIDAI Endpoint Agent")]
[assembly: AssemblyCompany("RS Siti Fatimah")]
[assembly: AssemblyProduct("SIDAI")]
[assembly: AssemblyVersion("0.2.0.0")]
[assembly: AssemblyFileVersion("0.2.0.0")]

internal static class Program
{
    private const string ServiceName = "PortalSifastAgent";
    private static readonly string DataDir = Path.Combine(
        Environment.GetFolderPath(Environment.SpecialFolder.CommonApplicationData),
        "PortalSifast Agent"
    );
    private static readonly string ConfigPath = Path.Combine(DataDir, "config.json");
    private static readonly string LogDir = Path.Combine(DataDir, "logs");

    [STAThread]
    private static void Main()
    {
        bool createdNew;
        using (var mutex = new Mutex(true, @"Global\SIDAI_Agent_Tray_SingleInstance", out createdNew))
        {
            if (!createdNew) return;
            Application.EnableVisualStyles();
            Application.SetCompatibleTextRenderingDefault(false);
            Application.Run(new TrayContext());
        }
    }

    private sealed class TrayContext : ApplicationContext
    {
        private readonly NotifyIcon _tray;
        private readonly ToolStripMenuItem _statusItem;
        private readonly ToolStripMenuItem _startItem;
        private readonly ToolStripMenuItem _stopItem;
        private readonly ToolStripMenuItem _restartItem;
        private readonly System.Windows.Forms.Timer _timer;
        private readonly Icon _iconOk;
        private readonly Icon _iconStop;
        private readonly Icon _iconWarn;

        public TrayContext()
        {
            _iconOk = BuildIcon(Color.FromArgb(34, 197, 94));
            _iconStop = BuildIcon(Color.FromArgb(255, 92, 92));
            _iconWarn = BuildIcon(Color.FromArgb(245, 158, 11));

            var menu = new ContextMenuStrip();
            _statusItem = new ToolStripMenuItem("Status: Memeriksa...") { Enabled = false };
            _startItem = new ToolStripMenuItem("Start Service", null, (s, e) => RunServiceAction("start"));
            _stopItem = new ToolStripMenuItem("Stop Service", null, (s, e) => RunServiceAction("stop"));
            _restartItem = new ToolStripMenuItem("Restart Service", null, (s, e) => RunServiceAction("restart"));

            menu.Items.Add(_statusItem);
            menu.Items.Add(new ToolStripSeparator());
            menu.Items.Add(_startItem);
            menu.Items.Add(_stopItem);
            menu.Items.Add(_restartItem);
            menu.Items.Add(new ToolStripSeparator());
            menu.Items.Add("Buka Dashboard SIDAI", null, (s, e) => OpenDashboard());
            menu.Items.Add("Buka Folder Log", null, (s, e) => OpenLogs());
            menu.Items.Add(new ToolStripSeparator());
            menu.Items.Add("Tutup Tray", null, (s, e) => ExitThread());

            _tray = new NotifyIcon
            {
                Icon = _iconWarn,
                Text = "SIDAI Agent Tray",
                ContextMenuStrip = menu,
                Visible = true,
            };
            _tray.DoubleClick += (s, e) => OpenDashboard();

            _timer = new System.Windows.Forms.Timer { Interval = 3000 };
            _timer.Tick += (s, e) => RefreshState();
            RefreshState();
            _timer.Start();
        }

        private static Icon BuildIcon(Color dotColor)
        {
            using (var bmp = new Bitmap(32, 32))
            using (var g = Graphics.FromImage(bmp))
            {
                g.SmoothingMode = SmoothingMode.AntiAlias;
                g.Clear(Color.Transparent);
                using (var bg = new SolidBrush(Color.FromArgb(19, 29, 40)))
                using (var ring = new Pen(Color.FromArgb(41, 182, 246), 2.5f))
                using (var dot = new SolidBrush(dotColor))
                {
                    g.FillEllipse(bg, 1, 1, 29, 29);
                    g.DrawEllipse(ring, 2, 2, 27, 27);
                    g.FillEllipse(dot, 8, 8, 16, 16);
                }
                return Icon.FromHandle(bmp.GetHicon());
            }
        }

        private void RefreshState()
        {
            try
            {
                using (var sc = new ServiceController(ServiceName))
                {
                    var st = sc.Status;
                    if (st == ServiceControllerStatus.Running)
                    {
                        _tray.Icon = _iconOk;
                        _tray.Text = "SIDAI Agent - Running";
                        _statusItem.Text = "Status: Running (Aktif)";
                        _startItem.Enabled = false;
                        _stopItem.Enabled = true;
                        _restartItem.Enabled = true;
                    }
                    else
                    {
                        _tray.Icon = _iconStop;
                        _tray.Text = "SIDAI Agent - " + st;
                        _statusItem.Text = "Status: " + st;
                        _startItem.Enabled = true;
                        _stopItem.Enabled = false;
                        _restartItem.Enabled = true;
                    }
                }
            }
            catch (InvalidOperationException)
            {
                _tray.Icon = _iconWarn;
                _tray.Text = "SIDAI Agent - Belum Terpasang";
                _statusItem.Text = "Status: Belum Terpasang";
                _startItem.Enabled = false;
                _stopItem.Enabled = false;
                _restartItem.Enabled = false;
            }
            catch (Exception)
            {
                _tray.Icon = _iconWarn;
                _tray.Text = "SIDAI Agent - Tidak Terbaca";
                _statusItem.Text = "Status: Tidak Terbaca";
            }
        }

        private static bool IsAdmin()
        {
            using (var id = WindowsIdentity.GetCurrent())
            {
                return new WindowsPrincipal(id).IsInRole(WindowsBuiltInRole.Administrator);
            }
        }

        private void RunServiceAction(string action)
        {
            try
            {
                if (IsAdmin())
                {
                    using (var sc = new ServiceController(ServiceName))
                    {
                        if (action == "start")
                        {
                            sc.Start();
                            sc.WaitForStatus(ServiceControllerStatus.Running, TimeSpan.FromSeconds(10));
                        }
                        else if (action == "stop")
                        {
                            sc.Stop();
                            sc.WaitForStatus(ServiceControllerStatus.Stopped, TimeSpan.FromSeconds(10));
                        }
                        else
                        {
                            if (sc.Status != ServiceControllerStatus.Stopped)
                            {
                                sc.Stop();
                                sc.WaitForStatus(ServiceControllerStatus.Stopped, TimeSpan.FromSeconds(10));
                            }
                            sc.Start();
                            sc.WaitForStatus(ServiceControllerStatus.Running, TimeSpan.FromSeconds(10));
                        }
                    }
                }
                else
                {
                    string psCmd = action == "start"
                        ? "Start-Service -Name '" + ServiceName + "'"
                        : action == "stop"
                            ? "Stop-Service -Name '" + ServiceName + "' -Force"
                            : "Restart-Service -Name '" + ServiceName + "' -Force";
                    var psi = new ProcessStartInfo("powershell.exe", "-NoProfile -Command \"" + psCmd + "\"")
                    {
                        Verb = "runas",
                        UseShellExecute = true,
                        WindowStyle = ProcessWindowStyle.Hidden,
                    };
                    var proc = Process.Start(psi);
                    if (proc != null) proc.WaitForExit(15000);
                }
            }
            catch (Exception ex)
            {
                MessageBox.Show("Gagal " + action + " service: " + ex.Message, "SIDAI Agent Tray",
                    MessageBoxButtons.OK, MessageBoxIcon.Warning);
            }
            RefreshState();
        }

        private static void OpenDashboard()
        {
            string url = "http://localhost:5100";
            try
            {
                if (File.Exists(ConfigPath))
                {
                    string raw = File.ReadAllText(ConfigPath);
                    var m = Regex.Match(raw, "\"server\"\\s*:\\s*\"([^\"]+)\"");
                    if (m.Success && !string.IsNullOrWhiteSpace(m.Groups[1].Value))
                    {
                        url = m.Groups[1].Value;
                    }
                }
            }
            catch { }
            try { Process.Start(new ProcessStartInfo(url) { UseShellExecute = true }); } catch { }
        }

        private static void OpenLogs()
        {
            if (Directory.Exists(LogDir))
            {
                Process.Start(new ProcessStartInfo("explorer.exe", "\"" + LogDir + "\"") { UseShellExecute = true });
            }
            else
            {
                MessageBox.Show("Folder log belum ada:\n" + LogDir, "SIDAI Agent Tray",
                    MessageBoxButtons.OK, MessageBoxIcon.Information);
            }
        }

        protected override void ExitThreadCore()
        {
            _timer.Stop();
            _timer.Dispose();
            _tray.Visible = false;
            _tray.Dispose();
            _iconOk.Dispose();
            _iconStop.Dispose();
            _iconWarn.Dispose();
            base.ExitThreadCore();
        }
    }
}
