using System;
using System.Collections.Generic;
using System.ComponentModel;
using System.Diagnostics;
using System.Drawing;
using System.Globalization;
using System.IO;
using System.IO.Compression;
using System.Runtime.InteropServices;
using System.Runtime.Serialization;
using System.Runtime.Serialization.Json;
using System.Security.Cryptography;
using System.Text;
using System.Threading;
using System.Windows.Forms;

namespace AciesServerLauncher
{
    [DataContract]
    internal sealed class ServerManifest
    {
        [DataMember(Name = "version")]
        public string Version { get; set; }

        [DataMember(Name = "buildId")]
        public string BuildId { get; set; }

        [DataMember(Name = "zipFile")]
        public string ZipFile { get; set; }

        [DataMember(Name = "zipBytes")]
        public long ZipBytes { get; set; }

        [DataMember(Name = "sha256")]
        public string Sha256 { get; set; }
    }

    internal sealed class PayloadDescriptor
    {
        public string SourceDir;
        public string ZipPath;
        public string Version;
        public string BuildId;
        public long ZipBytes;
        public string ExpectedSha256;
    }

    internal sealed class ProgressUpdate
    {
        public int Percent;
        public string DetailText;
    }

    internal sealed class SyncProgressForm : Form
    {
        private readonly Label _titleLabel;
        private readonly Label _subtitleLabel;
        private readonly ProgressBar _progressBar;
        private readonly Label _detailLabel;
        private readonly Button _cancelButton;
        private readonly Func<Action<ProgressUpdate>, CancellationToken, string> _work;
        private readonly CancellationTokenSource _cts = new CancellationTokenSource();

        public string ResultExePath { get; private set; }
        public Exception ResultError { get; private set; }
        public bool WasCancelled { get; private set; }

        public SyncProgressForm(string subtitle, Func<Action<ProgressUpdate>, CancellationToken, string> work)
        {
            _work = work;

            Text = "ACIES Scheduler";
            FormBorderStyle = FormBorderStyle.FixedDialog;
            StartPosition = FormStartPosition.CenterScreen;
            MaximizeBox = false;
            MinimizeBox = false;
            ControlBox = true;
            ClientSize = new Size(440, 178);
            BackColor = Color.White;
            Font = new Font("Segoe UI", 9.5f, FontStyle.Regular);

            try
            {
                Icon appIcon = Icon.ExtractAssociatedIcon(Application.ExecutablePath);
                if (appIcon != null)
                {
                    Icon = appIcon;
                }
            }
            catch
            {
                // Non-fatal if icon extraction fails.
            }

            PictureBox iconBox = new PictureBox
            {
                Location = new Point(20, 18),
                Size = new Size(36, 36),
                SizeMode = PictureBoxSizeMode.StretchImage,
            };
            if (Icon != null)
            {
                iconBox.Image = Icon.ToBitmap();
            }

            _titleLabel = new Label
            {
                Text = "ACIES Scheduler",
                Font = new Font("Segoe UI Semibold", 13f, FontStyle.Bold),
                ForeColor = Color.FromArgb(24, 34, 48),
                AutoSize = true,
                Location = new Point(66, 16),
            };

            _subtitleLabel = new Label
            {
                Text = subtitle,
                Font = new Font("Segoe UI", 9.5f, FontStyle.Regular),
                ForeColor = Color.FromArgb(75, 85, 99),
                AutoSize = false,
                Size = new Size(350, 22),
                Location = new Point(67, 42),
            };

            _progressBar = new ProgressBar
            {
                Location = new Point(20, 76),
                Size = new Size(400, 22),
                Minimum = 0,
                Maximum = 100,
                Value = 0,
                Style = ProgressBarStyle.Continuous,
            };

            _detailLabel = new Label
            {
                Text = "Preparing...",
                Font = new Font("Segoe UI", 8.75f, FontStyle.Regular),
                ForeColor = Color.FromArgb(100, 116, 139),
                AutoSize = false,
                Size = new Size(400, 20),
                Location = new Point(20, 104),
            };

            _cancelButton = new Button
            {
                Text = "Cancel",
                Size = new Size(88, 30),
                Location = new Point(332, 134),
                FlatStyle = FlatStyle.System,
            };
            _cancelButton.Click += (s, e) => RequestCancel();

            Controls.Add(iconBox);
            Controls.Add(_titleLabel);
            Controls.Add(_subtitleLabel);
            Controls.Add(_progressBar);
            Controls.Add(_detailLabel);
            Controls.Add(_cancelButton);

            FormClosing += OnFormClosing;
            Shown += OnFormShown;
        }

        private void RequestCancel()
        {
            if (!_cts.IsCancellationRequested)
            {
                _cancelButton.Enabled = false;
                _detailLabel.Text = "Cancelling...";
                _cts.Cancel();
            }
        }

        private void OnFormClosing(object sender, FormClosingEventArgs e)
        {
            if (ResultExePath == null && ResultError == null && !WasCancelled && e.CloseReason == CloseReason.UserClosing)
            {
                e.Cancel = true;
                RequestCancel();
            }
        }

        private void OnFormShown(object sender, EventArgs e)
        {
            Thread worker = new Thread(() =>
            {
                try
                {
                    string exePath = _work(ReportProgress, _cts.Token);
                    ResultExePath = exePath;
                }
                catch (OperationCanceledException)
                {
                    WasCancelled = true;
                }
                catch (Exception ex)
                {
                    ResultError = ex;
                }
                finally
                {
                    try
                    {
                        if (!IsDisposed && IsHandleCreated)
                        {
                            BeginInvoke((Action)(() =>
                            {
                                FormClosing -= OnFormClosing;
                                Close();
                            }));
                        }
                    }
                    catch
                    {
                        // Ignore shutdown race.
                    }
                }
            });
            worker.IsBackground = true;
            worker.Start();
        }

        private void ReportProgress(ProgressUpdate update)
        {
            if (update == null || IsDisposed || !IsHandleCreated)
            {
                return;
            }
            try
            {
                BeginInvoke((Action)(() =>
                {
                    if (IsDisposed) return;
                    int clamped = Math.Max(0, Math.Min(100, update.Percent));
                    _progressBar.Value = clamped;
                    if (!string.IsNullOrEmpty(update.DetailText))
                    {
                        _detailLabel.Text = update.DetailText;
                    }
                }));
            }
            catch
            {
                // Ignore UI shutdown races.
            }
        }

        protected override void Dispose(bool disposing)
        {
            if (disposing)
            {
                _cts.Dispose();
            }
            base.Dispose(disposing);
        }
    }

    internal static class Program
    {
        private const string PayloadSubdirName = "_acies-scheduler";
        private const string ManifestFileName = "manifest.json";
        private const string LegacyZipFileName = "acies-scheduler-portable.zip";
        private const string TargetAppExeName = "ACIES Scheduler.exe";
        private const string TargetHelperExeName = "acies-pdf-tools.exe";
        private const string CurrentMarkerFileName = "current.txt";

        [DllImport("user32.dll")]
        private static extern bool SetProcessDPIAware();

        [STAThread]
        private static int Main(string[] args)
        {
            try { SetProcessDPIAware(); } catch { }

            bool noUi = IsTruthyEnv("ACIES_LAUNCHER_NO_UI");
            bool syncOnly = IsTruthyEnv("ACIES_LAUNCHER_SYNC_ONLY");

            if (!noUi)
            {
                Application.EnableVisualStyles();
                Application.SetCompatibleTextRenderingDefault(false);
            }

            try
            {
                string cacheRoot = ResolveCacheRoot();
                Directory.CreateDirectory(cacheRoot);

                string cachedBuildId;
                string cachedExePath = TryGetCurrentCachedExe(cacheRoot, out cachedBuildId);

                PayloadDescriptor serverPayload = TryDiscoverServerPayload();

                // Fast path: already synced to the latest server build — launch with zero UI.
                if (serverPayload != null &&
                    !string.IsNullOrEmpty(cachedExePath) &&
                    string.Equals(cachedBuildId, serverPayload.BuildId, StringComparison.OrdinalIgnoreCase))
                {
                    TryCleanupOldVersions(cacheRoot, cachedBuildId);
                    return FinishOrLaunch(cachedExePath, args, syncOnly, serverPayload.SourceDir);
                }

                // Offline fallback: server unreachable, but we already have a cached local copy.
                if (serverPayload == null)
                {
                    if (!string.IsNullOrEmpty(cachedExePath))
                    {
                        return FinishOrLaunch(cachedExePath, args, syncOnly, null);
                    }

                    string fallbackHint = LauncherBuildConfig.DefaultServerPayloadDir;
                    string msg = "Could not reach the ACIES Scheduler server files to install the app.\n\n" +
                                 "Make sure you are connected to the office network or VPN and that the server folder is accessible:\n" +
                                 (!string.IsNullOrEmpty(fallbackHint) ? fallbackHint : Path.Combine(GetLauncherDir(), PayloadSubdirName));
                    ShowError(msg, noUi);
                    return 2;
                }

                // Need first-time sync or update to a newer server build.
                string mutexName = "Local\\ACIES_Scheduler_ServerLauncher_" + ShortHash(cacheRoot.ToLowerInvariant());
                bool createdNew;
                using (Mutex syncMutex = new Mutex(false, mutexName, out createdNew))
                {
                    bool acquired = false;
                    try
                    {
                        try
                        {
                            acquired = syncMutex.WaitOne(TimeSpan.FromMinutes(10));
                        }
                        catch (AbandonedMutexException)
                        {
                            acquired = true;
                        }

                        if (!acquired)
                        {
                            ShowError("Another ACIES Scheduler update is already in progress. Please wait a moment and try again.", noUi);
                            return 3;
                        }

                        // Re-check in case another launcher instance just finished syncing.
                        cachedExePath = TryGetCurrentCachedExe(cacheRoot, out cachedBuildId);
                        if (!string.IsNullOrEmpty(cachedExePath) &&
                            string.Equals(cachedBuildId, serverPayload.BuildId, StringComparison.OrdinalIgnoreCase))
                        {
                            return FinishOrLaunch(cachedExePath, args, syncOnly, serverPayload.SourceDir);
                        }

                        string subtitle = string.IsNullOrEmpty(cachedBuildId)
                            ? string.Format(CultureInfo.InvariantCulture, "Installing ACIES Scheduler {0}...", FormatVersion(serverPayload.Version))
                            : string.Format(CultureInfo.InvariantCulture, "Updating to ACIES Scheduler {0}...", FormatVersion(serverPayload.Version));

                        string syncedExePath = null;
                        Exception syncError = null;
                        bool cancelled = false;

                        if (noUi)
                        {
                            try
                            {
                                syncedExePath = SyncPayloadToCache(cacheRoot, serverPayload, null, CancellationToken.None);
                            }
                            catch (Exception ex)
                            {
                                syncError = ex;
                            }
                        }
                        else
                        {
                            using (SyncProgressForm form = new SyncProgressForm(
                                subtitle,
                                (report, token) => SyncPayloadToCache(cacheRoot, serverPayload, report, token)))
                            {
                                Application.Run(form);
                                syncedExePath = form.ResultExePath;
                                syncError = form.ResultError;
                                cancelled = form.WasCancelled;
                            }
                        }

                        if (cancelled)
                        {
                            if (!string.IsNullOrEmpty(cachedExePath) && !noUi)
                            {
                                DialogResult choice = MessageBox.Show(
                                    "Update cancelled.\n\nWould you like to launch your previously cached version instead?",
                                    "ACIES Scheduler",
                                    MessageBoxButtons.YesNo,
                                    MessageBoxIcon.Question);
                                if (choice == DialogResult.Yes)
                                {
                                    return FinishOrLaunch(cachedExePath, args, syncOnly, serverPayload.SourceDir);
                                }
                            }
                            return 4;
                        }

                        if (syncError != null)
                        {
                            if (!string.IsNullOrEmpty(cachedExePath))
                            {
                                if (noUi)
                                {
                                    Console.Error.WriteLine("Sync failed: " + syncError.Message);
                                    return 5;
                                }
                                DialogResult choice = MessageBox.Show(
                                    "Could not sync the latest update from the server:\n\n" + syncError.Message +
                                    "\n\nWould you like to launch your previously cached version instead?",
                                    "ACIES Scheduler Update Error",
                                    MessageBoxButtons.YesNo,
                                    MessageBoxIcon.Warning);
                                if (choice == DialogResult.Yes)
                                {
                                    return FinishOrLaunch(cachedExePath, args, syncOnly, serverPayload.SourceDir);
                                }
                                return 5;
                            }

                            ShowError("Failed to prepare ACIES Scheduler:\n\n" + syncError.Message, noUi);
                            return 5;
                        }

                        TryCleanupOldVersions(cacheRoot, serverPayload.BuildId);
                        return FinishOrLaunch(syncedExePath, args, syncOnly, serverPayload.SourceDir);
                    }
                    finally
                    {
                        if (acquired)
                        {
                            try { syncMutex.ReleaseMutex(); } catch { }
                        }
                    }
                }
            }
            catch (Exception ex)
            {
                ShowError("Unexpected error starting ACIES Scheduler:\n\n" + ex.Message, noUi);
                return 1;
            }
        }

        private static int FinishOrLaunch(string targetExePath, string[] args, bool syncOnly, string serverPayloadDir = null)
        {
            if (syncOnly)
            {
                Console.WriteLine(targetExePath);
                return 0;
            }

            string workingDir = Path.GetDirectoryName(targetExePath);
            ProcessStartInfo psi = new ProcessStartInfo
            {
                FileName = targetExePath,
                Arguments = BuildArgumentString(args),
                WorkingDirectory = workingDir,
                UseShellExecute = false,
            };
            string resolvedPayloadDir = serverPayloadDir;
            if (string.IsNullOrWhiteSpace(resolvedPayloadDir))
            {
                string localPayload = Path.Combine(GetLauncherDir(), PayloadSubdirName);
                if (Directory.Exists(localPayload))
                {
                    resolvedPayloadDir = localPayload;
                }
                else if (!string.IsNullOrWhiteSpace(LauncherBuildConfig.DefaultServerPayloadDir))
                {
                    resolvedPayloadDir = LauncherBuildConfig.DefaultServerPayloadDir;
                }
            }
            if (!string.IsNullOrWhiteSpace(resolvedPayloadDir))
            {
                psi.EnvironmentVariables["ACIES_SERVER_PAYLOAD_DIR"] = resolvedPayloadDir;
            }
            Process.Start(psi);
            return 0;
        }

        private static string GetLauncherDir()
        {
            return AppDomain.CurrentDomain.BaseDirectory.TrimEnd('\\', '/');
        }

        private static string ResolveCacheRoot()
        {
            string overrideDir = Environment.GetEnvironmentVariable("ACIES_LAUNCHER_CACHE_DIR");
            if (!string.IsNullOrWhiteSpace(overrideDir))
            {
                return Path.GetFullPath(overrideDir.Trim());
            }
            string localAppData = Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData);
            return Path.Combine(localAppData, "ACIES Scheduler", "server-cache");
        }

        private static string TryGetCurrentCachedExe(string cacheRoot, out string buildId)
        {
            buildId = null;
            string markerPath = Path.Combine(cacheRoot, CurrentMarkerFileName);
            if (!File.Exists(markerPath))
            {
                return null;
            }
            try
            {
                string id = File.ReadAllText(markerPath, Encoding.UTF8).Trim();
                if (!IsSafeBuildId(id))
                {
                    return null;
                }
                string versionDir = Path.Combine(cacheRoot, "versions", id);
                string exePath = Path.Combine(versionDir, TargetAppExeName);
                string helperPath = Path.Combine(versionDir, TargetHelperExeName);
                if (File.Exists(exePath) && File.Exists(helperPath))
                {
                    buildId = id;
                    return exePath;
                }
            }
            catch
            {
                return null;
            }
            return null;
        }

        private static PayloadDescriptor TryDiscoverServerPayload()
        {
            List<string> candidateDirs = new List<string>();

            string envSource = Environment.GetEnvironmentVariable("ACIES_LAUNCHER_SOURCE_DIR");
            if (!string.IsNullOrWhiteSpace(envSource))
            {
                candidateDirs.Add(envSource.Trim());
            }
            else
            {
                string launcherDir = GetLauncherDir();
                candidateDirs.Add(Path.Combine(launcherDir, PayloadSubdirName));
                candidateDirs.Add(launcherDir);

                if (!string.IsNullOrWhiteSpace(LauncherBuildConfig.DefaultServerPayloadDir))
                {
                    candidateDirs.Add(LauncherBuildConfig.DefaultServerPayloadDir.Trim());
                }
            }

            HashSet<string> seen = new HashSet<string>(StringComparer.OrdinalIgnoreCase);
            foreach (string rawDir in candidateDirs)
            {
                if (string.IsNullOrWhiteSpace(rawDir)) continue;
                string dir;
                try { dir = Path.GetFullPath(rawDir); } catch { continue; }
                if (!seen.Add(dir)) continue;

                // 1. Preferred: manifest.json in candidate directory.
                PayloadDescriptor fromManifest = TryLoadManifest(dir);
                if (fromManifest != null)
                {
                    return fromManifest;
                }

                // 2. Fallback: raw acies-scheduler-portable.zip directly beside launcher.
                PayloadDescriptor fromLegacyZip = TryLoadLegacyZip(dir);
                if (fromLegacyZip != null)
                {
                    return fromLegacyZip;
                }
            }

            return null;
        }

        private static PayloadDescriptor TryLoadManifest(string dir)
        {
            try
            {
                string manifestPath = Path.Combine(dir, ManifestFileName);
                if (!File.Exists(manifestPath))
                {
                    return null;
                }

                byte[] bytes = File.ReadAllBytes(manifestPath);
                ServerManifest manifest;
                using (MemoryStream ms = new MemoryStream(bytes))
                {
                    DataContractJsonSerializer serializer = new DataContractJsonSerializer(typeof(ServerManifest));
                    manifest = serializer.ReadObject(ms) as ServerManifest;
                }

                if (manifest == null || string.IsNullOrWhiteSpace(manifest.ZipFile))
                {
                    return null;
                }

                string zipName = Path.GetFileName(manifest.ZipFile.Trim());
                if (string.IsNullOrEmpty(zipName) || !string.Equals(zipName, manifest.ZipFile.Trim(), StringComparison.Ordinal))
                {
                    return null;
                }

                string zipPath = Path.Combine(dir, zipName);
                if (!File.Exists(zipPath))
                {
                    return null;
                }

                FileInfo fi = new FileInfo(zipPath);
                string version = string.IsNullOrWhiteSpace(manifest.Version) ? "latest" : manifest.Version.Trim();
                string buildId = string.IsNullOrWhiteSpace(manifest.BuildId)
                    ? SanitizeBuildId(version + "-" + fi.Length + "-" + fi.LastWriteTimeUtc.Ticks)
                    : SanitizeBuildId(manifest.BuildId.Trim());

                return new PayloadDescriptor
                {
                    SourceDir = dir,
                    ZipPath = zipPath,
                    Version = version,
                    BuildId = buildId,
                    ZipBytes = manifest.ZipBytes > 0 ? manifest.ZipBytes : fi.Length,
                    ExpectedSha256 = string.IsNullOrWhiteSpace(manifest.Sha256) ? null : manifest.Sha256.Trim().ToLowerInvariant(),
                };
            }
            catch
            {
                return null;
            }
        }

        private static PayloadDescriptor TryLoadLegacyZip(string dir)
        {
            try
            {
                string zipPath = Path.Combine(dir, LegacyZipFileName);
                if (!File.Exists(zipPath))
                {
                    return null;
                }

                FileInfo fi = new FileInfo(zipPath);
                string stamp = string.Format(
                    CultureInfo.InvariantCulture,
                    "portable-{0}-{1}",
                    fi.Length,
                    fi.LastWriteTimeUtc.ToString("yyyyMMddHHmmss", CultureInfo.InvariantCulture));

                return new PayloadDescriptor
                {
                    SourceDir = dir,
                    ZipPath = zipPath,
                    Version = "portable",
                    BuildId = SanitizeBuildId(stamp),
                    ZipBytes = fi.Length,
                    ExpectedSha256 = null,
                };
            }
            catch
            {
                return null;
            }
        }

        private static string SyncPayloadToCache(
            string cacheRoot,
            PayloadDescriptor payload,
            Action<ProgressUpdate> report,
            CancellationToken ct)
        {
            string stagingRoot = Path.Combine(cacheRoot, "staging");
            string versionsRoot = Path.Combine(cacheRoot, "versions");
            Directory.CreateDirectory(stagingRoot);
            Directory.CreateDirectory(versionsRoot);

            string runId = Guid.NewGuid().ToString("N").Substring(0, 8);
            string tempZipPath = Path.Combine(stagingRoot, payload.BuildId + "-" + runId + ".zip");
            string extractRoot = Path.Combine(stagingRoot, payload.BuildId + "-" + runId + "-extract");
            string finalVersionDir = Path.Combine(versionsRoot, payload.BuildId);

            try
            {
                // Phase 1 (0% -> 50%): Copy archive from server while hashing.
                string actualSha256 = CopyWithProgressAndHash(payload.ZipPath, tempZipPath, payload.ZipBytes, report, ct);

                if (!string.IsNullOrEmpty(payload.ExpectedSha256) &&
                    !string.Equals(actualSha256, payload.ExpectedSha256, StringComparison.OrdinalIgnoreCase))
                {
                    throw new InvalidDataException(
                        "Downloaded update failed integrity verification (SHA-256 mismatch). " +
                        "Please try again or contact Jacob if this persists.");
                }

                // Phase 2 (50% -> 98%): Extract archive safely to staging directory.
                Directory.CreateDirectory(extractRoot);
                ExtractZipSafelyWithProgress(tempZipPath, extractRoot, report, ct);

                // Locate payload root (nested "ACIES Scheduler\" or flat root).
                string nestedDir = Path.Combine(extractRoot, "ACIES Scheduler");
                string sourceAppDir;
                if (File.Exists(Path.Combine(nestedDir, TargetAppExeName)))
                {
                    sourceAppDir = nestedDir;
                }
                else if (File.Exists(Path.Combine(extractRoot, TargetAppExeName)))
                {
                    sourceAppDir = extractRoot;
                }
                else
                {
                    throw new InvalidDataException("Update package is missing " + TargetAppExeName + ".");
                }

                if (!File.Exists(Path.Combine(sourceAppDir, TargetHelperExeName)))
                {
                    throw new InvalidDataException("Update package is missing " + TargetHelperExeName + ".");
                }

                ct.ThrowIfCancellationRequested();

                // Phase 3 (98% -> 100%): Atomically move into versions\<buildId> and update current.txt.
                if (report != null)
                {
                    report(new ProgressUpdate
                    {
                        Percent = 99,
                        DetailText = "Finalizing installation...",
                    });
                }

                if (Directory.Exists(finalVersionDir))
                {
                    string staleDir = Path.Combine(stagingRoot, "stale-" + runId);
                    try
                    {
                        Directory.Move(finalVersionDir, staleDir);
                        TryDeleteDirectory(staleDir);
                    }
                    catch
                    {
                        TryDeleteDirectory(finalVersionDir);
                    }
                }

                // Scanners can briefly lock DLLs immediately after extraction.
                for (int attempt = 0; ; attempt++)
                {
                    ct.ThrowIfCancellationRequested();
                    try
                    {
                        Directory.Move(sourceAppDir, finalVersionDir);
                        break;
                    }
                    catch (IOException error)
                    {
                        int code = error.HResult & 0xffff;
                        if (attempt >= 12 || (code != 5 && code != 32)) throw;
                        ct.WaitHandle.WaitOne(250);
                    }
                    catch (UnauthorizedAccessException)
                    {
                        if (attempt >= 12) throw;
                        ct.WaitHandle.WaitOne(250);
                    }
                }

                string finalExePath = Path.Combine(finalVersionDir, TargetAppExeName);
                if (!File.Exists(finalExePath))
                {
                    throw new IOException("Finalized installation is missing " + TargetAppExeName + ".");
                }

                string markerTemp = Path.Combine(cacheRoot, CurrentMarkerFileName + "." + runId + ".tmp");
                string markerPath = Path.Combine(cacheRoot, CurrentMarkerFileName);
                File.WriteAllText(markerTemp, payload.BuildId, new UTF8Encoding(false));
                if (File.Exists(markerPath))
                {
                    File.Replace(markerTemp, markerPath, null);
                }
                else
                {
                    File.Move(markerTemp, markerPath);
                }

                if (report != null)
                {
                    report(new ProgressUpdate
                    {
                        Percent = 100,
                        DetailText = "Starting ACIES Scheduler...",
                    });
                }

                return finalExePath;
            }
            finally
            {
                TryDeleteFile(tempZipPath);
                TryDeleteDirectory(extractRoot);
            }
        }

        private static string CopyWithProgressAndHash(
            string sourcePath,
            string destPath,
            long expectedBytes,
            Action<ProgressUpdate> report,
            CancellationToken ct)
        {
            const int BufferSize = 256 * 1024;
            byte[] buffer = new byte[BufferSize];
            long totalBytes = expectedBytes;
            long copied = 0;

            using (FileStream input = new FileStream(sourcePath, FileMode.Open, FileAccess.Read, FileShare.Read, BufferSize, FileOptions.SequentialScan))
            using (FileStream output = new FileStream(destPath, FileMode.Create, FileAccess.Write, FileShare.None, BufferSize))
            using (SHA256 sha = SHA256.Create())
            {
                if (totalBytes <= 0)
                {
                    totalBytes = input.Length;
                }

                Stopwatch sw = Stopwatch.StartNew();
                long lastReportMs = -1000;

                int read;
                while ((read = input.Read(buffer, 0, buffer.Length)) > 0)
                {
                    ct.ThrowIfCancellationRequested();
                    output.Write(buffer, 0, read);
                    sha.TransformBlock(buffer, 0, read, null, 0);
                    copied += read;

                    if (report != null && (sw.ElapsedMilliseconds - lastReportMs >= 80 || copied >= totalBytes))
                    {
                        lastReportMs = sw.ElapsedMilliseconds;
                        int pct = totalBytes > 0 ? (int)Math.Min(50, (copied * 50L) / totalBytes) : 25;
                        report(new ProgressUpdate
                        {
                            Percent = pct,
                            DetailText = string.Format(
                                CultureInfo.InvariantCulture,
                                "Copying from server ({0:0.0} MB / {1:0.0} MB)...",
                                copied / 1048576.0,
                                Math.Max(totalBytes, copied) / 1048576.0),
                        });
                    }
                }

                sha.TransformFinalBlock(new byte[0], 0, 0);
                return BytesToHex(sha.Hash);
            }
        }

        private static void ExtractZipSafelyWithProgress(
            string zipPath,
            string extractRoot,
            Action<ProgressUpdate> report,
            CancellationToken ct)
        {
            string fullRoot = Path.GetFullPath(extractRoot);
            if (!fullRoot.EndsWith(Path.DirectorySeparatorChar.ToString(), StringComparison.Ordinal))
            {
                fullRoot += Path.DirectorySeparatorChar;
            }

            using (ZipArchive archive = ZipFile.OpenRead(zipPath))
            {
                int totalEntries = archive.Entries.Count;
                int extracted = 0;
                Stopwatch sw = Stopwatch.StartNew();
                long lastReportMs = -1000;

                foreach (ZipArchiveEntry entry in archive.Entries)
                {
                    ct.ThrowIfCancellationRequested();

                    string rawName = entry.FullName.Replace('/', Path.DirectorySeparatorChar);
                    if (Path.IsPathRooted(rawName))
                    {
                        throw new InvalidDataException("Unsafe absolute path in archive: " + entry.FullName);
                    }

                    string destPath = Path.GetFullPath(Path.Combine(fullRoot, rawName));
                    if (!destPath.StartsWith(fullRoot, StringComparison.OrdinalIgnoreCase))
                    {
                        throw new InvalidDataException("Unsafe path traversal in archive: " + entry.FullName);
                    }

                    if (string.IsNullOrEmpty(entry.Name))
                    {
                        Directory.CreateDirectory(destPath);
                    }
                    else
                    {
                        string parentDir = Path.GetDirectoryName(destPath);
                        if (!string.IsNullOrEmpty(parentDir))
                        {
                            Directory.CreateDirectory(parentDir);
                        }
                        entry.ExtractToFile(destPath, true);
                    }

                    extracted++;
                    if (report != null && (sw.ElapsedMilliseconds - lastReportMs >= 80 || extracted >= totalEntries))
                    {
                        lastReportMs = sw.ElapsedMilliseconds;
                        int pct = totalEntries > 0 ? 50 + (int)Math.Min(48, (extracted * 48L) / totalEntries) : 98;
                        report(new ProgressUpdate
                        {
                            Percent = pct,
                            DetailText = string.Format(
                                CultureInfo.InvariantCulture,
                                "Extracting application files ({0} / {1})...",
                                extracted,
                                totalEntries),
                        });
                    }
                }
            }
        }

        private static void TryCleanupOldVersions(string cacheRoot, string keepBuildId)
        {
            try
            {
                string versionsRoot = Path.Combine(cacheRoot, "versions");
                if (Directory.Exists(versionsRoot))
                {
                    foreach (string dir in Directory.GetDirectories(versionsRoot))
                    {
                        string name = Path.GetFileName(dir);
                        if (!string.Equals(name, keepBuildId, StringComparison.OrdinalIgnoreCase))
                        {
                            TryDeleteDirectory(dir);
                        }
                    }
                }

                string stagingRoot = Path.Combine(cacheRoot, "staging");
                if (Directory.Exists(stagingRoot))
                {
                    foreach (string dir in Directory.GetDirectories(stagingRoot))
                    {
                        TryDeleteDirectory(dir);
                    }
                    foreach (string file in Directory.GetFiles(stagingRoot))
                    {
                        TryDeleteFile(file);
                    }
                }
            }
            catch
            {
                // Best-effort cleanup; locked running versions are removed on a later launch.
            }
        }

        private static void TryDeleteDirectory(string path)
        {
            try
            {
                if (Directory.Exists(path))
                {
                    Directory.Delete(path, true);
                }
            }
            catch
            {
                // Ignore locked files.
            }
        }

        private static void TryDeleteFile(string path)
        {
            try
            {
                if (File.Exists(path))
                {
                    File.Delete(path);
                }
            }
            catch
            {
                // Ignore locked files.
            }
        }

        private static bool IsSafeBuildId(string buildId)
        {
            if (string.IsNullOrWhiteSpace(buildId) || buildId.Length > 100)
            {
                return false;
            }
            foreach (char ch in buildId)
            {
                bool ok = (ch >= 'a' && ch <= 'z') ||
                          (ch >= 'A' && ch <= 'Z') ||
                          (ch >= '0' && ch <= '9') ||
                          ch == '.' || ch == '-' || ch == '_';
                if (!ok) return false;
            }
            return !buildId.Contains("..");
        }

        private static string SanitizeBuildId(string raw)
        {
            if (string.IsNullOrWhiteSpace(raw)) return "default";
            StringBuilder sb = new StringBuilder(raw.Length);
            foreach (char ch in raw)
            {
                bool ok = (ch >= 'a' && ch <= 'z') ||
                          (ch >= 'A' && ch <= 'Z') ||
                          (ch >= '0' && ch <= '9') ||
                          ch == '.' || ch == '-' || ch == '_';
                sb.Append(ok ? ch : '_');
            }
            string cleaned = sb.ToString().Trim('.');
            return string.IsNullOrEmpty(cleaned) ? "default" : cleaned;
        }

        private static string FormatVersion(string version)
        {
            if (string.IsNullOrWhiteSpace(version)) return "";
            string trimmed = version.Trim();
            if (trimmed.StartsWith("v", StringComparison.OrdinalIgnoreCase) || !char.IsDigit(trimmed[0]))
            {
                return trimmed;
            }
            return "v" + trimmed;
        }

        private static string ShortHash(string value)
        {
            using (SHA256 sha = SHA256.Create())
            {
                byte[] hash = sha.ComputeHash(Encoding.UTF8.GetBytes(value ?? ""));
                return BytesToHex(hash).Substring(0, 12);
            }
        }

        private static string BytesToHex(byte[] bytes)
        {
            StringBuilder sb = new StringBuilder(bytes.Length * 2);
            for (int i = 0; i < bytes.Length; i++)
            {
                sb.Append(bytes[i].ToString("x2", CultureInfo.InvariantCulture));
            }
            return sb.ToString();
        }

        private static string BuildArgumentString(string[] args)
        {
            if (args == null || args.Length == 0) return string.Empty;
            List<string> quoted = new List<string>(args.Length);
            foreach (string arg in args)
            {
                if (arg == null) continue;
                if (arg.Length == 0)
                {
                    quoted.Add("\"\"");
                    continue;
                }
                if (arg.IndexOfAny(new[] { ' ', '\t', '\n', '\v', '"' }) < 0)
                {
                    quoted.Add(arg);
                    continue;
                }

                StringBuilder sb = new StringBuilder();
                sb.Append('"');
                int backslashes = 0;
                for (int i = 0; i < arg.Length; i++)
                {
                    char c = arg[i];
                    if (c == '\\')
                    {
                        backslashes++;
                    }
                    else if (c == '"')
                    {
                        sb.Append('\\', backslashes * 2 + 1);
                        sb.Append('"');
                        backslashes = 0;
                    }
                    else
                    {
                        if (backslashes > 0)
                        {
                            sb.Append('\\', backslashes);
                            backslashes = 0;
                        }
                        sb.Append(c);
                    }
                }
                if (backslashes > 0)
                {
                    sb.Append('\\', backslashes * 2);
                }
                sb.Append('"');
                quoted.Add(sb.ToString());
            }
            return string.Join(" ", quoted);
        }

        private static bool IsTruthyEnv(string name)
        {
            string val = Environment.GetEnvironmentVariable(name);
            if (string.IsNullOrWhiteSpace(val)) return false;
            val = val.Trim().ToLowerInvariant();
            return val == "1" || val == "true" || val == "yes";
        }

        private static void ShowError(string message, bool noUi)
        {
            if (noUi)
            {
                Console.Error.WriteLine(message);
                return;
            }
            MessageBox.Show(message, "ACIES Scheduler", MessageBoxButtons.OK, MessageBoxIcon.Error);
        }
    }
}
