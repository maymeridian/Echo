/*
packaging/windows/Echo.cs
Author: maymeridian
Description: Echo.exe, the Windows app: a window that shows Echo's page and runs its engine.
             - The engine is the Python server in the python folder beside this file
               (echo_voice.desktop). It listens on this computer only, runs without a console,
               and stops when the window closes.
             - The page is shown by WebView2, the Edge component that comes with Windows 11 and
               is installed on nearly every Windows 10 computer.
             - Voices and takes, the window's own settings and the log are in
               %LOCALAPPDATA%\Echo.
             - Built by build.py with the C# 5 compiler that is part of Windows, so the code
               keeps to that version of the language.
*/

using System;
using System.Collections.Generic;
using System.ComponentModel;
using System.Diagnostics;
using System.Drawing;
using System.Globalization;
using System.IO;
using System.Net;
using System.Net.Http;
using System.Net.Sockets;
using System.Runtime.InteropServices;
using System.Threading;
using System.Threading.Tasks;
using System.Windows.Forms;
using Microsoft.Web.WebView2.Core;
using Microsoft.Web.WebView2.WinForms;
using Microsoft.Win32;

namespace EchoApp
{
    // --- START ---

    /// <summary>Starts the app, or brings the window that is already open to the front.</summary>
    internal static class Program
    {
        // Also the installer's AppMutex and the shortcut's AppUserModelID (Echo.iss).
        internal const string AppId = "maymeridian.Echo";

        /// <summary>Runs the app; returns the exit code.</summary>
        [STAThread]
        private static int Main()
        {
            Application.EnableVisualStyles();
            Application.SetCompatibleTextRenderingDefault(false);
            Native.SetCurrentProcessExplicitAppUserModelID(AppId);
            using (var mutex = new Mutex(false, AppId))
            using (var show = new EventWaitHandle(false, EventResetMode.AutoReset, AppId + ".show"))
            using (var shown = new EventWaitHandle(false, EventResetMode.AutoReset, AppId + ".shown"))
            {
                if (!IsFirst(mutex, show, shown)) return 0;
                Application.Run(new MainWindow(show, shown));
                mutex.ReleaseMutex();
            }
            return 0;
        }

        /// <summary>
        /// Is this the only Echo running? If another is, it is asked to show its window. One that
        /// is closing doesn't answer, so this waits for it to finish and then takes its place.
        /// </summary>
        private static bool IsFirst(Mutex mutex, EventWaitHandle show, EventWaitHandle shown)
        {
            if (Take(mutex, 0)) return true;
            shown.Reset();
            Native.AllowSetForegroundWindow(Native.AnyProcess);
            show.Set();
            for (int i = 0; i < 60; i++) // up to 15 s: closing takes a few seconds at most
            {
                if (shown.WaitOne(0)) return false;
                if (Take(mutex, 250))
                {
                    show.Reset();
                    return true;
                }
            }
            return false;
        }

        /// <summary>Takes the mutex within this many milliseconds, if it can.</summary>
        private static bool Take(Mutex mutex, int milliseconds)
        {
            try
            {
                return mutex.WaitOne(milliseconds);
            }
            catch (AbandonedMutexException) // the Echo that held it crashed: it is ours now
            {
                return true;
            }
        }
    }

    // --- THE ENGINE ---

    /// <summary>The Python server behind the page, as a hidden process that ends with this one.</summary>
    internal sealed class Engine : IDisposable
    {
        // The page keeps its settings (the microphone, the last page) by address, so the port
        // should be the same each time: the first free one of these.
        private const int FirstPort = 47120;
        private const int Ports = 10;

        // The first start after an installation reads every library from the disk while the virus
        // scanner checks it, which can take a minute on a slow computer.
        private const int StartSeconds = 180;

        private readonly string home;
        private readonly Log log;
        private readonly IntPtr job; // ends the engine and its own processes with this one
        private Process process;
        private bool stopping;

        /// <summary>Raised on another thread when the engine stops without being asked to.</summary>
        public event EventHandler Stopped;

        /// <summary>The page's address, once the engine has been started.</summary>
        public string Address { get; private set; }

        /// <summary>An engine that keeps its data in `home`.</summary>
        public Engine(string home, Log log)
        {
            this.home = home;
            this.log = log;
            job = Native.KillOnCloseJob();
        }

        /// <summary>Starts the engine, and returns once its page answers.</summary>
        public async Task Start()
        {
            // 1. The process: the bundled Python, with Deno (yt-dlp needs it for YouTube) first
            //    on its path and the bundled models. Libraries installed for the user's own
            //    Python are kept out by a user folder that doesn't exist.
            string folder = AppDomain.CurrentDomain.BaseDirectory;
            string python = Path.Combine(folder, "python");
            int port = FreePort();
            var start = new ProcessStartInfo(Path.Combine(python, "python.exe"))
            {
                Arguments = "-m echo_voice.desktop --port " + port.ToString(CultureInfo.InvariantCulture),
                WorkingDirectory = home,
                UseShellExecute = false,
                CreateNoWindow = true,
                RedirectStandardInput = true,
                RedirectStandardOutput = true,
                RedirectStandardError = true,
            };
            var environment = start.EnvironmentVariables;
            environment["PATH"] = Path.Combine(folder, "deno") + ";" + environment["PATH"];
            environment["PYTHONUSERBASE"] = Path.Combine(python, "user");
            environment["ECHO_MODELS"] = Path.Combine(folder, "models");
            if (string.IsNullOrEmpty(environment["ECHO_DATA"]))
            {
                environment["ECHO_DATA"] = Path.Combine(home, "data");
            }

            // 2. Start it. What it prints goes to the log, and if it stops by itself the window
            //    hears of it.
            var started = new Process { StartInfo = start, EnableRaisingEvents = true };
            started.OutputDataReceived += (s, e) => log.Write(e.Data);
            started.ErrorDataReceived += (s, e) => log.Write(e.Data);
            log.Write("Starting the engine on port " + port + ".");
            started.Start();
            Native.AssignProcessToJobObject(job, started.Handle);
            started.BeginOutputReadLine();
            started.BeginErrorReadLine();
            process = started;
            Address = "http://127.0.0.1:" + port.ToString(CultureInfo.InvariantCulture);

            // 3. Wait for the page to answer.
            await Answer(started);
            started.Exited += (s, e) =>
            {
                log.Write("The engine stopped with code " + started.ExitCode + ".");
                var handler = Stopped;
                if (!stopping && handler != null) handler(this, EventArgs.Empty);
            };
            if (started.HasExited) throw new EngineException("Echo's engine stopped while it was starting.");
        }

        /// <summary>Returns once the engine's page answers; throws if it stops or takes too long.</summary>
        private async Task Answer(Process started)
        {
            var clock = Stopwatch.StartNew();
            using (var client = new HttpClient(new HttpClientHandler { UseProxy = false }))
            {
                client.Timeout = TimeSpan.FromSeconds(5);
                while (clock.Elapsed.TotalSeconds < StartSeconds)
                {
                    if (started.HasExited)
                    {
                        throw new EngineException("Echo's engine stopped while it was starting.");
                    }
                    try
                    {
                        string config = await client.GetStringAsync(Address + "/api/config");
                        if (config.Contains("\"desktop\":true"))
                        {
                            log.Write("The engine answered after " + clock.ElapsedMilliseconds + " ms.");
                            return;
                        }
                    }
                    catch (HttpRequestException) // not listening yet
                    {
                    }
                    catch (TaskCanceledException) // no answer in time
                    {
                    }
                    await Task.Delay(100);
                }
            }
            throw new EngineException("Echo's engine didn't start in " + StartSeconds / 60 + " minutes.");
        }

        /// <summary>The first of the ports that nothing is using.</summary>
        private static int FreePort()
        {
            for (int port = FirstPort; port < FirstPort + Ports; port++)
            {
                var listener = new TcpListener(IPAddress.Loopback, port) { ExclusiveAddressUse = true };
                try
                {
                    listener.Start();
                    return port;
                }
                catch (SocketException)
                {
                }
                finally
                {
                    listener.Stop();
                }
            }
            throw new EngineException(
                "Other programs are using every port Echo can use (" + FirstPort + " to " +
                (FirstPort + Ports - 1) + ").");
        }

        /// <summary>
        /// Stops the engine: closing its input asks it to, and it is ended if it hasn't gone
        /// after this many milliseconds.
        /// </summary>
        public void Stop(int milliseconds)
        {
            stopping = true;
            if (process == null) return;
            try
            {
                process.StandardInput.Close();
                if (!process.WaitForExit(milliseconds)) process.Kill();
            }
            catch (Exception exc) // it has gone already
            {
                log.Write("Stopping the engine: " + exc.Message);
            }
            process = null;
        }

        /// <summary>Forgets an engine that has stopped, so another can be started.</summary>
        public void Forget()
        {
            Stop(0);
            stopping = false;
        }

        /// <summary>Ends whatever is left of the engine and its processes.</summary>
        public void Dispose()
        {
            stopping = true;
            Native.CloseHandle(job);
        }
    }

    /// <summary>The engine couldn't be started; the message is shown to the user.</summary>
    internal sealed class EngineException : Exception
    {
        /// <summary>A failure to start, in words for the user.</summary>
        public EngineException(string message) : base(message)
        {
        }
    }

    // --- THE LOG ---

    /// <summary>echo.log: this start's messages. The previous start's are in echo.previous.log.</summary>
    internal sealed class Log
    {
        private readonly object writing = new object();

        /// <summary>The log file.</summary>
        public string Path { get; private set; }

        /// <summary>A new log in `home`; the last one is kept beside it.</summary>
        public Log(string home)
        {
            Path = System.IO.Path.Combine(home, "echo.log");
            string previous = System.IO.Path.Combine(home, "echo.previous.log");
            try
            {
                File.Delete(previous);
                if (File.Exists(Path)) File.Move(Path, previous);
            }
            catch (IOException) // open in another program: this start's messages are added to it
            {
            }
            catch (UnauthorizedAccessException)
            {
            }
        }

        /// <summary>Adds a line, with the time. A log that can't be written stops nothing.</summary>
        public void Write(string line)
        {
            if (line == null) return;
            string time = DateTime.Now.ToString("yyyy-MM-dd HH:mm:ss.fff ", CultureInfo.InvariantCulture);
            lock (writing)
            {
                try
                {
                    File.AppendAllText(Path, time + line + Environment.NewLine);
                }
                catch (IOException)
                {
                }
                catch (UnauthorizedAccessException)
                {
                }
            }
        }
    }

    // --- THE WINDOW'S SETTINGS ---

    /// <summary>The appearance chosen on the page (theme.js). Dark is the default.</summary>
    internal enum Theme
    {
        Dark = 0,
        Light = 1,
        System = 2,
    }

    /// <summary>Where the window was, the page's zoom and its appearance, kept in window.txt
    /// between starts.</summary>
    internal sealed class Placement
    {
        private readonly string file;

        /// <summary>The window's place when it isn't maximised; empty when none is known.</summary>
        public Rectangle Bounds;

        /// <summary>Was it maximised?</summary>
        public bool Maximised;

        /// <summary>The page's zoom; 1 is 100%.</summary>
        public double Zoom = 1;

        /// <summary>The page's appearance when it was last open.</summary>
        public Theme Theme = Theme.Dark;

        /// <summary>The settings saved in `home`, or the defaults.</summary>
        public Placement(string home)
        {
            file = Path.Combine(home, "window.txt");
            try
            {
                string[] parts = File.ReadAllText(file).Split(' ');
                var numbers = new List<double>();
                foreach (string part in parts)
                {
                    numbers.Add(double.Parse(part, CultureInfo.InvariantCulture));
                }
                Bounds = new Rectangle(
                    (int)numbers[0], (int)numbers[1], (int)numbers[2], (int)numbers[3]);
                Maximised = numbers[4] != 0;
                Zoom = Math.Max(0.5, Math.Min(3, numbers[5]));
                // Before 1.3 there were six numbers, and no choice of appearance.
                if (numbers.Count > 6 && Enum.IsDefined(typeof(Theme), (int)numbers[6]))
                {
                    Theme = (Theme)(int)numbers[6];
                }
            }
            catch (Exception) // the first start, or a file that doesn't read
            {
                Bounds = Rectangle.Empty;
            }
        }

        /// <summary>Saves the settings. If that fails, the next start uses the last ones.</summary>
        public void Save()
        {
            try
            {
                File.WriteAllText(file, string.Format(
                    CultureInfo.InvariantCulture,
                    "{0} {1} {2} {3} {4} {5} {6}",
                    Bounds.X, Bounds.Y, Bounds.Width, Bounds.Height, Maximised ? 1 : 0, Zoom,
                    (int)Theme));
            }
            catch (IOException)
            {
            }
            catch (UnauthorizedAccessException)
            {
            }
        }
    }

    // --- THE WINDOW ---

    /// <summary>The app's one window: a line of text while Echo starts, then its page.</summary>
    internal sealed class MainWindow : Form
    {
        // The window's size at 100% scaling. At the least the page keeps its sidebar, which it
        // drops under 760 px.
        private static readonly Size FirstSize = new Size(1280, 860);
        private static readonly Size LeastSize = new Size(900, 600);

        // The page's own background in each theme (--bg in style.css), so nothing flashes.
        private static readonly Color LightBack = Color.FromArgb(0xf6, 0xf5, 0xf2);
        private static readonly Color DarkBack = Color.FromArgb(0x14, 0x14, 0x13);
        private static readonly Color LightText = Color.FromArgb(0x6b, 0x68, 0x61);
        private static readonly Color DarkText = Color.FromArgb(0x9a, 0x96, 0x8c);
        // The title and the window's edge (--text and --line).
        private static readonly Color LightTitle = Color.FromArgb(0x1c, 0x1b, 0x19);
        private static readonly Color DarkTitle = Color.FromArgb(0xec, 0xeb, 0xe6);
        private static readonly Color LightEdge = Color.FromArgb(0xe2, 0xdf, 0xd8);
        private static readonly Color DarkEdge = Color.FromArgb(0x33, 0x31, 0x2d);

        private const string RuntimePage = "https://go.microsoft.com/fwlink/p/?LinkId=2124703";

        // What stays on the page's right-click menu, by WebView2's names.
        private static readonly HashSet<string> MenuItems = new HashSet<string>
        {
            "undo", "redo", "cut", "copy", "paste", "selectAll",
        };

        private readonly string home;
        private readonly Log log;
        private readonly Placement placement;
        private readonly Engine engine;
        private readonly EventWaitHandle show;
        private readonly EventWaitHandle shown;
        private RegisteredWaitHandle waiting;
        private readonly Label message;
        private WebView2 web;
        private bool closing;

        /// <summary>
        /// The window. `show` is set by another start of Echo, asking for this window; `shown`
        /// answers it.
        /// </summary>
        public MainWindow(EventWaitHandle show, EventWaitHandle shown)
        {
            // 1. Echo's folder, its log and the window's last place
            string local = Environment.GetEnvironmentVariable("LOCALAPPDATA");
            if (string.IsNullOrEmpty(local))
            {
                local = Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData);
            }
            home = Path.Combine(local, "Echo");
            Directory.CreateDirectory(home);
            log = new Log(home);
            log.Write("Echo " + Application.ProductVersion + " on " + Environment.OSVersion + ".");
            placement = new Placement(home);
            engine = new Engine(home, log);
            engine.Stopped += (s, e) => OnWindowThread(EngineStopped);

            // 2. The window, with a line of text until the page is there
            Text = "Echo";
            Icon = Icon.ExtractAssociatedIcon(Application.ExecutablePath);
            AutoScaleMode = AutoScaleMode.None; // Place and OnDpiChanged do it
            message = new Label
            {
                Dock = DockStyle.Fill,
                Font = new Font("Segoe UI", 12),
                Text = "Starting Echo…",
                TextAlign = ContentAlignment.MiddleCenter,
            };
            Controls.Add(message);
            Place();
            ApplyTheme();
            SystemEvents.UserPreferenceChanged += ThemeChanged;

            // 3. Come to the front when Echo is started again
            this.show = show;
            this.shown = shown;
            waiting = ThreadPool.RegisterWaitForSingleObject(
                show, (state, timedOut) => OnWindowThread(ComeForward), null, Timeout.Infinite, false);
        }

        /// <summary>Runs this on the window's thread, unless the window has gone.</summary>
        private void OnWindowThread(Action action)
        {
            try
            {
                if (!closing && IsHandleCreated) BeginInvoke(action);
            }
            catch (InvalidOperationException) // it closed just now
            {
            }
        }

        /// <summary>Puts the window where it was last, or in the middle of the screen.</summary>
        private void Place()
        {
            float scale = DeviceDpi / 96f;
            MinimumSize = Size.Round(new SizeF(LeastSize.Width * scale, LeastSize.Height * scale));
            foreach (Screen screen in Screen.AllScreens)
            {
                // Enough of it must be on a screen that is still there to be dragged by.
                Rectangle seen = Rectangle.Intersect(screen.WorkingArea, placement.Bounds);
                if (seen.Width < 200 || seen.Height < 100) continue;
                StartPosition = FormStartPosition.Manual;
                Bounds = placement.Bounds;
                if (placement.Maximised) WindowState = FormWindowState.Maximized;
                return;
            }
            Rectangle area = Screen.PrimaryScreen.WorkingArea;
            StartPosition = FormStartPosition.CenterScreen;
            Size = new Size(
                Math.Min((int)(FirstSize.Width * scale), area.Width),
                Math.Min((int)(FirstSize.Height * scale), area.Height));
        }

        /// <summary>Moved to a screen with another scaling: the least size follows it.</summary>
        protected override void OnDpiChanged(DpiChangedEventArgs e)
        {
            float scale = e.DeviceDpiNew / 96f;
            MinimumSize = Size.Round(new SizeF(LeastSize.Width * scale, LeastSize.Height * scale));
            base.OnDpiChanged(e);
        }

        /// <summary>Starts the engine and the page's view at once, then opens the page.</summary>
        protected override async void OnShown(EventArgs e)
        {
            base.OnShown(e);
            await Begin();
        }

        /// <summary>Starts Echo and shows its page; asks what to do if that fails.</summary>
        private async Task Begin()
        {
            string problem;
            try
            {
                message.Text = "Starting Echo…";
                message.Show();
                Task answering = engine.Start();
                if (web == null) await MakeView();
                await answering;
                if (closing) return;
                web.CoreWebView2.Navigate(engine.Address);
                return;
            }
            catch (WebView2RuntimeNotFoundException exc)
            {
                log.Write(exc.ToString());
                if (!closing) AskForRuntime();
                return;
            }
            catch (Exception exc) // whatever it was, say so and offer to try again
            {
                log.Write(exc.ToString());
                problem = exc is EngineException ? exc.Message : "Echo couldn't start: " + exc.Message;
            }
            if (!closing) await AskToRetry(problem);
        }

        /// <summary>Says what went wrong, then starts again or closes, as the user chooses.</summary>
        private async Task AskToRetry(string problem)
        {
            message.Text = problem;
            DialogResult answer = MessageBox.Show(
                this,
                problem + "\n\nThe details are in " + log.Path + ".",
                "Echo",
                MessageBoxButtons.RetryCancel,
                MessageBoxIcon.Error);
            if (answer != DialogResult.Retry)
            {
                Close();
                return;
            }
            engine.Forget();
            await Begin();
        }

        /// <summary>The engine stopped while Echo was open.</summary>
        private async void EngineStopped()
        {
            if (closing) return;
            if (web != null) web.Hide();
            message.Show();
            await AskToRetry("Echo's engine stopped. Everything saved so far is safe.");
        }

        /// <summary>WebView2 isn't installed: offers Microsoft's download, and closes.</summary>
        private void AskForRuntime()
        {
            DialogResult answer = MessageBox.Show(
                this,
                "Echo needs the Microsoft Edge WebView2 Runtime, which isn't installed on this " +
                "computer.\n\nDownload it from Microsoft now? Start Echo again once it is installed.",
                "Echo",
                MessageBoxButtons.YesNo,
                MessageBoxIcon.Information);
            if (answer == DialogResult.Yes) OpenOutside(RuntimePage);
            Close();
        }

        // --- THE PAGE'S VIEW ---

        /// <summary>Makes the view that shows the page, behind the line of text.</summary>
        private async Task MakeView()
        {
            // 1. The view, with its cache and settings in Echo's folder
            var environment = await CoreWebView2Environment.CreateAsync(
                null, Path.Combine(home, "webview"), null);
            var view = new WebView2 { Dock = DockStyle.Fill, Visible = false };
            view.DefaultBackgroundColor = BackColor;
            Controls.Add(view);
            await view.EnsureCoreWebView2Async(environment);
            CoreWebView2 core = view.CoreWebView2;
            log.Write("WebView2 " + environment.BrowserVersionString + ".");

            // 2. An app's window rather than a browser's: no reload, print, find or developer
            //    keys, no saved form entries, and no page behind this one to swipe back to
            CoreWebView2Settings settings = core.Settings;
            settings.AreBrowserAcceleratorKeysEnabled = false;
            settings.AreDevToolsEnabled = false;
            settings.IsGeneralAutofillEnabled = false;
            settings.IsPasswordAutosaveEnabled = false;
            settings.IsStatusBarEnabled = false;
            settings.IsSwipeNavigationEnabled = false;

            // 3. What the page may do
            core.PermissionRequested += AllowMicrophone;
            core.NavigationStarting += StayOnThePage;
            core.NewWindowRequested += OpenLink;
            core.DownloadStarting += (s, e) => e.Cancel = true;
            core.ContextMenuRequested += TrimMenu;
            core.WebMessageReceived += Hear;
            core.ProcessFailed += ViewFailed;

            // 4. The page appears once it has loaded, at the zoom it had
            core.NavigationCompleted += (s, e) =>
            {
                view.ZoomFactor = placement.Zoom;
                message.Hide();
                view.Show();
                view.Focus();
            };
            view.KeyDown += Zoom;
            web = view;
        }

        /// <summary>Is this address on the engine's page?</summary>
        private bool IsOwn(string address)
        {
            Uri uri;
            return engine.Address != null
                && Uri.TryCreate(address, UriKind.Absolute, out uri)
                && uri.GetLeftPart(UriPartial.Authority) == engine.Address;
        }

        /// <summary>Echo's own page may use the microphone without asking; nothing else may.</summary>
        private void AllowMicrophone(object sender, CoreWebView2PermissionRequestedEventArgs e)
        {
            bool allowed = e.PermissionKind == CoreWebView2PermissionKind.Microphone && IsOwn(e.Uri);
            e.State = allowed ? CoreWebView2PermissionState.Allow : CoreWebView2PermissionState.Deny;
        }

        /// <summary>Only Echo's page opens in the window; a web address opens in the browser.</summary>
        private void StayOnThePage(object sender, CoreWebView2NavigationStartingEventArgs e)
        {
            if (IsOwn(e.Uri)) return;
            e.Cancel = true;
            OpenOutside(e.Uri);
        }

        /// <summary>A link to a video opens in the browser.</summary>
        private void OpenLink(object sender, CoreWebView2NewWindowRequestedEventArgs e)
        {
            e.Handled = true;
            OpenOutside(e.Uri);
        }

        /// <summary>Opens a web address in the default browser. Anything else is ignored: the
        /// links come from what was pasted, and Windows would run other kinds.</summary>
        private void OpenOutside(string address)
        {
            Uri uri;
            if (!Uri.TryCreate(address, UriKind.Absolute, out uri)) return;
            if (uri.Scheme != Uri.UriSchemeHttp && uri.Scheme != Uri.UriSchemeHttps) return;
            Launch(uri.AbsoluteUri);
        }

        /// <summary>Has Windows open this.</summary>
        private void Launch(string target)
        {
            try
            {
                Process.Start(new ProcessStartInfo(target) { UseShellExecute = true });
            }
            catch (Win32Exception exc) // no program for it
            {
                log.Write("Opening " + target + ": " + exc.Message);
            }
        }

        /// <summary>The right-click menu: the editing commands on text, and nothing elsewhere.</summary>
        private static void TrimMenu(object sender, CoreWebView2ContextMenuRequestedEventArgs e)
        {
            if (!e.ContextMenuTarget.IsEditable && !e.ContextMenuTarget.HasSelection)
            {
                e.Handled = true;
                return;
            }
            for (int i = e.MenuItems.Count - 1; i >= 0; i--)
            {
                if (!MenuItems.Contains(e.MenuItems[i].Name)) e.MenuItems.RemoveAt(i);
            }
        }

        /// <summary>What the page says: open Windows' microphone settings, or its appearance.</summary>
        private void Hear(object sender, CoreWebView2WebMessageReceivedEventArgs e)
        {
            if (!IsOwn(e.Source)) return;
            string text;
            try
            {
                text = e.TryGetWebMessageAsString();
            }
            catch (ArgumentException) // not text
            {
                return;
            }
            if (text == "microphone-settings") Launch("ms-settings:privacy-microphone");
            else if (text == "theme-dark") Follow(Theme.Dark);
            else if (text == "theme-light") Follow(Theme.Light);
            else if (text == "theme-system") Follow(Theme.System);
        }

        /// <summary>The process drawing the page crashed: it is loaded again. If WebView2 itself
        /// went, the view is made again.</summary>
        private async void ViewFailed(object sender, CoreWebView2ProcessFailedEventArgs e)
        {
            log.Write("WebView2: " + e.ProcessFailedKind + ", " + e.Reason + ".");
            if (closing) return;
            if (e.ProcessFailedKind == CoreWebView2ProcessFailedKind.RenderProcessExited)
            {
                web.CoreWebView2.Reload();
            }
            else if (e.ProcessFailedKind == CoreWebView2ProcessFailedKind.BrowserProcessExited)
            {
                WebView2 gone = web;
                web = null;
                Controls.Remove(gone);
                gone.Dispose();
                message.Show();
                await MakeView();
                web.CoreWebView2.Navigate(engine.Address);
            }
        }

        /// <summary>Ctrl and plus, minus or 0: the page larger, smaller, or at 100%.</summary>
        private void Zoom(object sender, KeyEventArgs e)
        {
            if (!e.Control || e.Alt) return;
            double zoom = web.ZoomFactor;
            if (e.KeyCode == Keys.Oemplus || e.KeyCode == Keys.Add) zoom = Math.Min(3, zoom * 1.1);
            else if (e.KeyCode == Keys.OemMinus || e.KeyCode == Keys.Subtract) zoom = Math.Max(0.5, zoom / 1.1);
            else if (e.KeyCode == Keys.D0 || e.KeyCode == Keys.NumPad0) zoom = 1;
            else return;
            web.ZoomFactor = zoom;
            e.Handled = true;
        }

        // --- THEME, FOCUS AND CLOSING ---

        /// <summary>The page's appearance was chosen, or it loaded with this one.</summary>
        private void Follow(Theme theme)
        {
            placement.Theme = theme;
            ApplyTheme();
        }

        /// <summary>Are apps dark in Windows' own settings?</summary>
        private static bool WindowsIsDark()
        {
            object light = Registry.GetValue(
                @"HKEY_CURRENT_USER\Software\Microsoft\Windows\CurrentVersion\Themes\Personalize",
                "AppsUseLightTheme",
                1);
            return light is int && (int)light == 0;
        }

        /// <summary>Colours the window, its title bar included, as the page is coloured.</summary>
        private void ApplyTheme()
        {
            bool dark = placement.Theme == Theme.Dark
                || (placement.Theme == Theme.System && WindowsIsDark());
            BackColor = dark ? DarkBack : LightBack;
            message.ForeColor = dark ? DarkText : LightText;
            if (web != null) web.DefaultBackgroundColor = BackColor;
            // The title bar's buttons, then its own colours: Windows can be set to paint the
            // active window's bar and edge in its accent colour. Windows 10 has only the first.
            Tell(Native.UseImmersiveDarkMode, dark ? 1 : 0);
            Tell(Native.CaptionColour, ColorTranslator.ToWin32(BackColor));
            Tell(Native.TextColour, ColorTranslator.ToWin32(dark ? DarkTitle : LightTitle));
            Tell(Native.BorderColour, ColorTranslator.ToWin32(dark ? DarkEdge : LightEdge));
        }

        /// <summary>Sets one of the frame's attributes; a Windows without it ignores this.</summary>
        private void Tell(int attribute, int value)
        {
            Native.DwmSetWindowAttribute(Handle, attribute, ref value, sizeof(int));
        }

        /// <summary>Windows' settings changed; the theme may have.</summary>
        private void ThemeChanged(object sender, UserPreferenceChangedEventArgs e)
        {
            if (e.Category == UserPreferenceCategory.General) OnWindowThread(ApplyTheme);
        }

        /// <summary>Echo was started again: shows this window, and says it has.</summary>
        private void ComeForward()
        {
            if (WindowState == FormWindowState.Minimized)
            {
                WindowState = placement.Maximised ? FormWindowState.Maximized : FormWindowState.Normal;
            }
            Activate();
            Native.SetForegroundWindow(Handle);
            shown.Set();
        }

        /// <summary>Notes whether the window is maximised, to restore it to that.</summary>
        protected override void OnResize(EventArgs e)
        {
            base.OnResize(e);
            if (placement != null && WindowState != FormWindowState.Minimized)
            {
                placement.Maximised = WindowState == FormWindowState.Maximized;
            }
        }

        /// <summary>Saves the window's place, lets go of the microphone with the page, and stops
        /// the engine. The window goes at once; the rest takes a second or two.</summary>
        protected override void OnFormClosing(FormClosingEventArgs e)
        {
            base.OnFormClosing(e);
            if (e.Cancel || closing) return;
            closing = true;
            // 1. The window's place and zoom
            placement.Bounds = WindowState == FormWindowState.Normal ? Bounds : RestoreBounds;
            if (web != null && web.CoreWebView2 != null && web.Visible) placement.Zoom = web.ZoomFactor;
            placement.Save();
            Hide();
            // 2. Stop listening for another start, and to Windows' settings
            waiting.Unregister(null);
            SystemEvents.UserPreferenceChanged -= ThemeChanged;
            // 3. The page, then the engine: 4 s when Windows is shutting down, which waits 5
            if (web != null) web.Dispose();
            engine.Stop(e.CloseReason == CloseReason.WindowsShutDown ? 4000 : 15000);
            engine.Dispose();
            log.Write("Closed.");
        }
    }

    // --- WINDOWS ---

    /// <summary>The Windows functions .NET Framework has no wrapper for.</summary>
    internal static class Native
    {
        internal const int AnyProcess = -1; // ASFW_ANY
        internal const int UseImmersiveDarkMode = 20; // DWMWA_USE_IMMERSIVE_DARK_MODE
        internal const int BorderColour = 34; // DWMWA_BORDER_COLOR, from Windows 11
        internal const int CaptionColour = 35; // DWMWA_CAPTION_COLOR, from Windows 11
        internal const int TextColour = 36; // DWMWA_TEXT_COLOR, from Windows 11
        private const uint KillOnJobClose = 0x2000; // JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
        private const int ExtendedLimitInformation = 9; // JobObjectExtendedLimitInformation

        [StructLayout(LayoutKind.Sequential)]
        private struct BasicLimits
        {
            public long PerProcessUserTimeLimit;
            public long PerJobUserTimeLimit;
            public uint LimitFlags;
            public UIntPtr MinimumWorkingSetSize;
            public UIntPtr MaximumWorkingSetSize;
            public uint ActiveProcessLimit;
            public UIntPtr Affinity;
            public uint PriorityClass;
            public uint SchedulingClass;
        }

        [StructLayout(LayoutKind.Sequential)]
        private struct ExtendedLimits
        {
            public BasicLimits Basic;
            public ulong ReadOperations;
            public ulong WriteOperations;
            public ulong OtherOperations;
            public ulong ReadBytes;
            public ulong WriteBytes;
            public ulong OtherBytes;
            public UIntPtr ProcessMemoryLimit;
            public UIntPtr JobMemoryLimit;
            public UIntPtr PeakProcessMemoryUsed;
            public UIntPtr PeakJobMemoryUsed;
        }

        /// <summary>
        /// A job object whose processes all end when its handle closes, which Windows does if
        /// this process crashes: no engine is left running without a window.
        /// </summary>
        internal static IntPtr KillOnCloseJob()
        {
            IntPtr job = CreateJobObject(IntPtr.Zero, null);
            var limits = new ExtendedLimits();
            limits.Basic.LimitFlags = KillOnJobClose;
            int size = Marshal.SizeOf(limits);
            if (!SetInformationJobObject(job, ExtendedLimitInformation, ref limits, size))
            {
                throw new Win32Exception();
            }
            return job;
        }

        [DllImport("kernel32.dll", CharSet = CharSet.Unicode, SetLastError = true)]
        private static extern IntPtr CreateJobObject(IntPtr attributes, string name);

        [DllImport("kernel32.dll", SetLastError = true)]
        private static extern bool SetInformationJobObject(
            IntPtr job, int kind, ref ExtendedLimits limits, int size);

        [DllImport("kernel32.dll", SetLastError = true)]
        internal static extern bool AssignProcessToJobObject(IntPtr job, IntPtr process);

        [DllImport("kernel32.dll", SetLastError = true)]
        internal static extern bool CloseHandle(IntPtr handle);

        [DllImport("user32.dll")]
        internal static extern bool SetForegroundWindow(IntPtr window);

        [DllImport("user32.dll")]
        internal static extern bool AllowSetForegroundWindow(int processId);

        [DllImport("dwmapi.dll")]
        internal static extern int DwmSetWindowAttribute(
            IntPtr window, int attribute, ref int value, int size);

        [DllImport("shell32.dll", CharSet = CharSet.Unicode)]
        internal static extern int SetCurrentProcessExplicitAppUserModelID(string id);
    }
}
