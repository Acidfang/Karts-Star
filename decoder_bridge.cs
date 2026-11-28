using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.Drawing;
using System.Globalization;
using System.IO;
using System.Text;
using System.Threading;
using System.Windows.Forms;
using Decoder17;

public static class IndoorRacewayDecoder
{
    private static readonly CultureInfo Format = CultureInfo.InvariantCulture;
    private static readonly Queue<string> Log = new Queue<string>();
    private static readonly object OutboxLock = new object();
    private static string outbox;
    private static volatile bool connected;
    private static volatile bool receiving;

    private static void PublishStatus()
    {
        string path = Path.Combine(outbox, "bridge.status");
        string temp = path + ".new";
        string status = receiving ? "Decoder connected - receiving data"
            : connected ? "Decoder connected - waiting for data"
            : "Decoder disconnected - reconnecting";
        try
        {
            File.WriteAllText(temp, status, new UTF8Encoding(false));
            if (File.Exists(path))
                File.Replace(temp, path, null);
            else
                File.Move(temp, path);
        }
        catch (IOException) { }
        catch (UnauthorizedAccessException) { }
    }

    private static void Write(string line)
    {
        Console.WriteLine(line);
        lock (Log)
        {
            Log.Enqueue(line);
            if (Log.Count > 500)
                Log.Dequeue();
        }
    }

    private static void Emit(passing pass)
    {
        if (pass == null || pass.transponder <= 0 || pass.hits < 0)
            return;
        DateTime timestamp = pass.rtcTime_dt;
        if (timestamp.Year < 2000)
            timestamp = pass.pcTime.Year >= 2000 ? pass.pcTime : DateTime.Now;
        if (timestamp.Kind == DateTimeKind.Utc)
            timestamp = timestamp.ToLocalTime();
        int rssi = Math.Max(0, (int)pass.strength);
        var line = string.Format(Format, "{0} | DECODER RSSI:{1} TX:{2} HITS:{3}",
            timestamp.ToString("dd/MM/yyyy hh:mm:ss.ffffff tt", Format), rssi, pass.transponder, pass.hits);
        if (outbox != null)
        {
            lock (OutboxLock)
            {
                string stem = Path.Combine(outbox, DateTime.UtcNow.Ticks.ToString("D19", Format) + "-" + Guid.NewGuid().ToString("N"));
                try
                {
                    byte[] bytes = Encoding.UTF8.GetBytes(line + "\n");
                    using (var stream = new FileStream(stem + ".tmp", FileMode.CreateNew, FileAccess.Write, FileShare.None,
                                                       4096, FileOptions.WriteThrough))
                    {
                        stream.Write(bytes, 0, bytes.Length);
                        stream.Flush(true);
                    }
                    File.Move(stem + ".tmp", stem + ".hit");
                }
                catch (IOException error) { Write("DECODER queue write failed: " + error.Message); }
                catch (UnauthorizedAccessException error) { Write("DECODER queue write failed: " + error.Message); }
            }
        }
        Write(line);
    }

    public static void SelfTest(string queuePath)
    {
        if (!string.IsNullOrWhiteSpace(queuePath))
            outbox = Directory.CreateDirectory(queuePath).FullName;
        Emit(new passing {
            rtcTime_dt = new DateTime(2026, 11, 27, 11, 52, 40).AddMilliseconds(125),
            strength = 3,
            transponder = 123,
            hits = 5
        });
    }

    private static bool Acquire(Mutex mutex, int wait)
    {
        try { return mutex.WaitOne(wait); }
        catch (AbandonedMutexException) { return true; }
    }

    public static void Run(string ip, int port, string queuePath, bool standby)
    {
        RunReceiver(@"Local\IndoorRacewayDecoderBridge", @"Local\IndoorRacewayDecoderSpare",
                    standby, () => Receive(ip, port, queuePath));
    }

    private static void RunReceiver(string receiverName, string spareName, bool standby, Action receive)
    {
        using (var instance = new Mutex(false, receiverName))
        {
            bool started;
            if (standby)
            {
                using (var spare = new Mutex(false, spareName))
                {
                    if (!Acquire(spare, 0)) return;
                    try { started = Acquire(instance, Timeout.Infinite); }
                    finally { spare.ReleaseMutex(); }
                }
            }
            else
                started = Acquire(instance, 0);
            if (!started)
            {
                Write("The Indoor Raceway decoder bridge is already running.");
                return;
            }
            try { receive(); }
            finally { instance.ReleaseMutex(); }
        }
    }

    private static void Receive(string ip, int port, string queuePath)
    {
        outbox = Directory.CreateDirectory(queuePath).FullName;
        foreach (var file in Directory.GetFiles(outbox, "*.tmp"))
        {
            if (File.ReadAllText(file).EndsWith("\n", StringComparison.Ordinal))
                File.Move(file, Path.ChangeExtension(file, ".hit"));
        }
        // The decoder library owns the connection and reconnect timer.
        var decoder = new Decoder17.Decoder(ip, port, 0, "pixelcomv1", 1, "DECODER");
        decoder.P3Passing += (sender, args) => Emit(args.Pass);
        decoder.DecoderSocketConnection += (sender, args) => {
            connected = args.Connected;
            if (!args.Connected) receiving = false;
            Write(string.Format("DECODER {0}: {1}", args.Connected ? "connected" : "disconnected", args.Ip));
        };
        decoder.DecoderReceivingData += (sender, args) => {
            receiving = args.Receiving;
            Write(args.Receiving ? "DECODER receiving data" : "DECODER not receiving data");
        };
        Write(string.Format("Indoor Raceway decoder bridge started for {0}:{1}", ip, port));
        try
        {
            RunTray();
        }
        finally
        {
            decoder.DisconnectSocket();
        }
    }

    private static void RunTray()
    {
        using (var context = new ApplicationContext())
        using (var form = new Form { Text = "Indoor Raceway Decoder Console", Width = 750, Height = 420 })
        using (var output = new TextBox {
            Multiline = true, ReadOnly = true, ScrollBars = ScrollBars.Both, WordWrap = false,
            Dock = DockStyle.Fill, Font = new Font("Consolas", 10)
        })
        using (var tray = new NotifyIcon { Icon = SystemIcons.Application, Text = "Indoor Raceway Decoder" })
        using (var menu = new ContextMenuStrip())
        using (var timer = new System.Windows.Forms.Timer { Interval = 300 })
        {
            form.Controls.Add(output);
            form.FormClosing += (sender, args) => {
                if (args.CloseReason == CloseReason.UserClosing) { args.Cancel = true; form.Hide(); }
            };
            EventHandler show = (sender, args) => { form.Show(); form.WindowState = FormWindowState.Normal; form.Activate(); };
            menu.Items.Add("View Console", null, show);
            menu.Items.Add("Stop Decoder", null, (sender, args) => context.ExitThread());
            tray.ContextMenuStrip = menu;
            tray.DoubleClick += show;
            tray.Visible = true;
            PublishStatus();
            var heartbeat = Stopwatch.StartNew();
            timer.Tick += (sender, args) => {
                if (heartbeat.ElapsedMilliseconds >= 3000) {
                    heartbeat.Restart();
                    PublishStatus();
                }
                if (!form.Visible) return;
                string snapshot;
                lock (Log) snapshot = string.Join(Environment.NewLine, Log.ToArray());
                if (output.Text == snapshot) return;
                output.Text = snapshot;
                output.SelectionStart = output.TextLength;
                output.ScrollToCaret();
            };
            timer.Start();
            Application.Run(context);
            tray.Visible = false;
        }
    }
}
