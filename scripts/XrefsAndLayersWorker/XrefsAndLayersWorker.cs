using System;
using System.Collections.Generic;
using System.IO;
using System.Linq;
using System.Text;
using Autodesk.AutoCAD.ApplicationServices.Core;
using Autodesk.AutoCAD.DatabaseServices;
using Autodesk.AutoCAD.Runtime;

namespace Acies.XrefsAndLayersWorker
{
    public class Commands
    {
        private static string SafeField(string value)
        {
            if (string.IsNullOrEmpty(value)) return "";
            return value.Replace('\t', ' ').Replace('\r', ' ').Replace('\n', ' ');
        }

        private static bool IsProtectedDeleteLayer(string layerName)
        {
            if (string.IsNullOrWhiteSpace(layerName)) return true;
            var trimmed = layerName.Trim();
            if (trimmed.Equals("0", StringComparison.OrdinalIgnoreCase)) return true;
            if (trimmed.Equals("Defpoints", StringComparison.OrdinalIgnoreCase)) return true;
            if (trimmed.Contains("|")) return true;
            return false;
        }

        private static bool IsDwgOpenInAutoCad(string dwgPath)
        {
            if (string.IsNullOrWhiteSpace(dwgPath)) return false;
            foreach (var ext in new[] { ".dwl", ".dwl2" })
            {
                string lockPath;
                try { lockPath = Path.ChangeExtension(dwgPath, ext); }
                catch { continue; }
                if (string.IsNullOrEmpty(lockPath) || !File.Exists(lockPath)) continue;
                try
                {
                    using (File.Open(lockPath, FileMode.Open, FileAccess.ReadWrite, FileShare.None))
                    {
                    }
                }
                catch (IOException)
                {
                    return true;
                }
                catch
                {
                    // Not conclusive; keep checking.
                }
            }
            return false;
        }

        private static string ResolveXrefFilePath(string sourceDwg, string savedPath)
        {
            if (string.IsNullOrWhiteSpace(savedPath)) return "";
            try
            {
                var expanded = Environment.ExpandEnvironmentVariables(savedPath.Trim());
                var hostDir = Path.GetDirectoryName(sourceDwg) ?? "";
                var candidates = new List<string>();
                if (Path.IsPathRooted(expanded))
                {
                    candidates.Add(expanded);
                }
                else if (!string.IsNullOrEmpty(hostDir))
                {
                    candidates.Add(Path.Combine(hostDir, expanded));
                }

                string leaf = "";
                try { leaf = Path.GetFileName(expanded); } catch { }
                if (!string.IsNullOrEmpty(leaf) && !string.IsNullOrEmpty(hostDir))
                {
                    candidates.Add(Path.Combine(hostDir, leaf));
                }

                foreach (var candidate in candidates)
                {
                    try
                    {
                        if (File.Exists(candidate))
                        {
                            return Path.GetFullPath(candidate);
                        }
                        if (string.IsNullOrEmpty(Path.GetExtension(candidate)) && File.Exists(candidate + ".dwg"))
                        {
                            return Path.GetFullPath(candidate + ".dwg");
                        }
                    }
                    catch { }
                }
            }
            catch { }
            return "";
        }

        private static void WriteProgress(string message)
        {
            try
            {
                var doc = Application.DocumentManager?.MdiActiveDocument;
                doc?.Editor?.WriteMessage("\n" + message + "\n");
            }
            catch { }
        }

        // -----------------------------------------------------------------
        // FAST SINGLE-SESSION SCAN (XREFs + LAYERS via Database.ReadDwgFile)
        // -----------------------------------------------------------------
        private sealed class ScanItem
        {
            public string Key;
            public string Path;
            public bool IsSelected;
            public int SelectedIndex;
            public string ReferencedBy;
        }

        [CommandMethod("ACIESXLSFASTSCAN")]
        public static void FastScan()
        {
            var listPath = Environment.GetEnvironmentVariable("ACIES_XLS_SCAN_LIST");
            var outPath = Environment.GetEnvironmentVariable("ACIES_XLS_SCAN_OUT");
            var scanAllLayers = !string.Equals(
                Environment.GetEnvironmentVariable("ACIES_XLS_SCAN_ALL_LAYERS"),
                "0",
                StringComparison.OrdinalIgnoreCase);

            if (string.IsNullOrWhiteSpace(listPath) || string.IsNullOrWhiteSpace(outPath) || !File.Exists(listPath))
            {
                WriteProgress("PROGRESS: ERROR: Fast scan missing input/output paths.");
                return;
            }

            var utf8NoBom = new UTF8Encoding(false);
            var lines = new List<string>();
            var drawings = new Dictionary<string, ScanItem>(StringComparer.OrdinalIgnoreCase);
            var queue = new Queue<ScanItem>();
            var seenLayers = new HashSet<string>(StringComparer.OrdinalIgnoreCase);

            int selectedOrder = 0;
            foreach (var rawLine in File.ReadAllLines(listPath, Encoding.UTF8))
            {
                var trimmed = (rawLine ?? "").Trim();
                if (string.IsNullOrEmpty(trimmed) || !File.Exists(trimmed)) continue;
                var full = Path.GetFullPath(trimmed);
                if (drawings.ContainsKey(full)) continue;
                selectedOrder++;
                var item = new ScanItem
                {
                    Key = full.ToLowerInvariant(),
                    Path = full,
                    IsSelected = true,
                    SelectedIndex = selectedOrder,
                    ReferencedBy = ""
                };
                drawings[full] = item;
                queue.Enqueue(item);
            }

            int scannedCount = 0;
            while (queue.Count > 0)
            {
                var item = queue.Dequeue();
                scannedCount++;
                var label = Path.GetFileName(item.Path);
                if (!item.IsSelected && !string.IsNullOrEmpty(item.ReferencedBy))
                {
                    label += " (referenced by " + item.ReferencedBy + ")";
                }
                WriteProgress($"PROGRESS: Scanning {scannedCount} of {scannedCount + queue.Count}: {label}");

                lines.Add($"DWG\t{SafeField(item.Path)}\t{(item.IsSelected ? "1" : "0")}\t{SafeField(item.ReferencedBy)}");

                try
                {
                    using (var db = new Database(false, true))
                    {
                        db.ReadDwgFile(item.Path, FileOpenMode.OpenForReadAndAllShare, true, "");
                        db.CloseInput(true);

                        using (var tr = db.TransactionManager.StartTransaction())
                        {
                            var bt = (BlockTable)tr.GetObject(db.BlockTableId, OpenMode.ForRead);

                            // First pass: map top-level XREF names to whether their target file exists on disk
                            // so dependent ("parent|child") records can report databaseAvailable accurately.
                            var parentExists = new Dictionary<string, bool>(StringComparer.OrdinalIgnoreCase);
                            var xrefRecords = new List<BlockTableRecord>();
                            foreach (ObjectId btrId in bt)
                            {
                                var btr = (BlockTableRecord)tr.GetObject(btrId, OpenMode.ForRead);
                                if (btr.IsFromExternalReference || btr.IsFromOverlayReference)
                                {
                                    xrefRecords.Add(btr);
                                    if (!btr.IsDependent)
                                    {
                                        var target = ResolveXrefFilePath(item.Path, btr.PathName ?? "");
                                        parentExists[btr.Name] = !string.IsNullOrEmpty(target);
                                    }
                                }
                            }

                            foreach (var btr in xrefRecords)
                            {
                                var rawName = btr.Name ?? "";
                                var savedPath = btr.PathName ?? "";
                                bool isDependent = btr.IsDependent;
                                bool isOverlay = btr.IsFromOverlayReference;
                                bool hasHostRef = btr.GetBlockReferenceIds(true, false).Count > 0;
                                var resolvedTarget = isDependent ? "" : ResolveXrefFilePath(item.Path, savedPath);
                                bool isResolved = !string.IsNullOrEmpty(resolvedTarget);

                                bool dbAvailable = false;
                                int pipeIdx = rawName.IndexOf('|');
                                if (pipeIdx > 0)
                                {
                                    var parentName = rawName.Substring(0, pipeIdx);
                                    dbAvailable = parentExists.TryGetValue(parentName, out var ok) && ok;
                                }

                                lines.Add(
                                    "XREF\t" +
                                    SafeField(item.Path) + "\t" +
                                    SafeField(rawName) + "\t" +
                                    SafeField(savedPath) + "\t" +
                                    (isDependent ? "1" : "0") + "\t" +
                                    (isResolved ? "1" : "0") + "\t" +
                                    (isOverlay ? "1" : "0") + "\t" +
                                    (dbAvailable ? "1" : "0") + "\t" +
                                    (hasHostRef ? "1" : "0")
                                );

                                // Follow directly-placed XREFs so nested XREFs can be listed under their parent DWG.
                                if (!isDependent && hasHostRef && !string.IsNullOrEmpty(resolvedTarget) &&
                                    resolvedTarget.EndsWith(".dwg", StringComparison.OrdinalIgnoreCase))
                                {
                                    if (!drawings.ContainsKey(resolvedTarget))
                                    {
                                        var child = new ScanItem
                                        {
                                            Key = resolvedTarget.ToLowerInvariant(),
                                            Path = resolvedTarget,
                                            IsSelected = false,
                                            SelectedIndex = 0,
                                            ReferencedBy = Path.GetFileName(item.Path)
                                        };
                                        drawings[resolvedTarget] = child;
                                        queue.Enqueue(child);
                                    }
                                }
                            }

                            // Layers: collect ONLY from selected discipline DWGs (never referenced XREF DWGs).
                            if (item.IsSelected && (scanAllLayers || item.SelectedIndex == 1))
                            {
                                var lt = (LayerTable)tr.GetObject(db.LayerTableId, OpenMode.ForRead);
                                foreach (ObjectId ltrId in lt)
                                {
                                    var ltr = (LayerTableRecord)tr.GetObject(ltrId, OpenMode.ForRead);
                                    var layName = (ltr.Name ?? "").Trim();
                                    if (!string.IsNullOrEmpty(layName) && seenLayers.Add(layName))
                                    {
                                        lines.Add("LAYER\t" + SafeField(layName));
                                    }
                                }
                            }

                            tr.Commit();
                        }
                    }
                }
                catch (System.Exception ex)
                {
                    lines.Add($"FAIL\t{SafeField(item.Path)}\t{SafeField(ex.Message)}");
                }
            }

            File.WriteAllLines(outPath, lines, utf8NoBom);
            File.WriteAllText(outPath + ".ready", "OK", utf8NoBom);
        }

        // -----------------------------------------------------------------
        // FAST SINGLE-SESSION UPDATE (XREFs + DELETE + FREEZE + THAW + SAVE)
        // -----------------------------------------------------------------
        private sealed class DwgUpdatePlan
        {
            public string SourceDwg;
            public List<(string Name, string NewPath)> Xrefs = new List<(string, string)>();
            public List<string> Deletes = new List<string>();
            public List<string> Freezes = new List<string>();
            public List<string> Thaws = new List<string>();
        }

        private static void EnsureZeroCurrent(Database db, Transaction tr, LayerTable lt)
        {
            if (!lt.Has("0")) return;
            var zeroId = lt["0"];
            var zero = (LayerTableRecord)tr.GetObject(zeroId, OpenMode.ForWrite);
            zero.IsFrozen = false;
            zero.IsLocked = false;
            zero.IsOff = false;
            db.Clayer = zeroId;
        }

        private static DwgVersion ChooseSaveVersion(Database db)
        {
            var orig = db.OriginalFileVersion;
            // Preserve original DWG format when supported (AC1021 = R2007+); otherwise Current.
            if (orig >= DwgVersion.AC1021 && orig <= DwgVersion.Current)
            {
                return orig;
            }
            return DwgVersion.Current;
        }

        [CommandMethod("ACIESXLSFASTUPDATE")]
        public static void FastUpdate()
        {
            var manifestPath = Environment.GetEnvironmentVariable("ACIES_XLS_UPDATE_MANIFEST");
            var outPath = Environment.GetEnvironmentVariable("ACIES_XLS_UPDATE_OUT");
            if (string.IsNullOrWhiteSpace(manifestPath) || string.IsNullOrWhiteSpace(outPath) || !File.Exists(manifestPath))
            {
                WriteProgress("PROGRESS: ERROR: Fast update missing manifest/output paths.");
                return;
            }

            var utf8NoBom = new UTF8Encoding(false);
            var plansByKey = new Dictionary<string, DwgUpdatePlan>(StringComparer.OrdinalIgnoreCase);
            var orderedPlans = new List<DwgUpdatePlan>();

            DwgUpdatePlan GetOrAddPlan(string dwgPath)
            {
                if (!plansByKey.TryGetValue(dwgPath, out var plan))
                {
                    plan = new DwgUpdatePlan { SourceDwg = dwgPath };
                    plansByKey[dwgPath] = plan;
                    orderedPlans.Add(plan);
                }
                return plan;
            }

            foreach (var rawLine in File.ReadAllLines(manifestPath, Encoding.UTF8))
            {
                if (string.IsNullOrWhiteSpace(rawLine)) continue;
                var parts = rawLine.Split('\t');
                if (parts.Length < 2) continue;
                var op = parts[0];
                var dwg = parts[1];
                if (string.IsNullOrWhiteSpace(dwg)) continue;
                var plan = GetOrAddPlan(dwg);
                if (op == "XREF" && parts.Length >= 4)
                {
                    plan.Xrefs.Add((parts[2], parts[3]));
                }
                else if (op == "DELETE" && parts.Length >= 3)
                {
                    plan.Deletes.Add(parts[2]);
                }
                else if (op == "FREEZE" && parts.Length >= 3)
                {
                    plan.Freezes.Add(parts[2]);
                }
                else if (op == "THAW" && parts.Length >= 3)
                {
                    plan.Thaws.Add(parts[2]);
                }
            }

            var reportLines = new List<string>();
            void LogRow(string dwg, string opType, string name, string exists, string action, string result, string detail)
            {
                reportLines.Add(string.Join("\t", new[]
                {
                    SafeField(dwg),
                    SafeField(opType),
                    SafeField(name),
                    SafeField(exists),
                    SafeField(action),
                    SafeField(result),
                    SafeField(detail)
                }));
            }

            for (int i = 0; i < orderedPlans.Count; i++)
            {
                var plan = orderedPlans[i];
                var dwgPath = plan.SourceDwg;
                var dwgName = Path.GetFileName(dwgPath);
                WriteProgress($"PROGRESS: Updating {i + 1} of {orderedPlans.Count}: {dwgName}");

                string tempSavePath = null;
                try
                {
                    var deleteSet = new HashSet<string>(plan.Deletes, StringComparer.OrdinalIgnoreCase);
                    var freezeSet = new HashSet<string>(plan.Freezes, StringComparer.OrdinalIgnoreCase);
                    bool anyDeleteNeedsEditor = false;
                    var dwgRows = new List<(string opType, string name, string exists, string action, string result, string detail)>();

                    using (var db = new Database(false, true))
                    {
                        db.ReadDwgFile(dwgPath, FileOpenMode.OpenForReadAndAllShare, true, "");
                        db.CloseInput(true);

                        var saveVersion = ChooseSaveVersion(db);

                        using (var tr = db.TransactionManager.StartTransaction())
                        {
                            var bt = (BlockTable)tr.GetObject(db.BlockTableId, OpenMode.ForRead);
                            var lt = (LayerTable)tr.GetObject(db.LayerTableId, OpenMode.ForRead);

                            // 1) XREF path updates
                            foreach (var (xrefName, newPath) in plan.Xrefs)
                            {
                                if (!bt.Has(xrefName))
                                {
                                    dwgRows.Add(("XREF", xrefName, "F", "PATH", "NOT_FOUND", ""));
                                    continue;
                                }
                                var btr = (BlockTableRecord)tr.GetObject(bt[xrefName], OpenMode.ForRead);
                                var oldPath = btr.PathName ?? "";
                                if (!btr.IsFromExternalReference && !btr.IsFromOverlayReference)
                                {
                                    dwgRows.Add(("XREF", xrefName, "T", "PATH", "NOT_XREF", ""));
                                }
                                else if (btr.IsDependent)
                                {
                                    dwgRows.Add(("XREF", xrefName, "T", "PATH", "READ_ONLY_DEPENDENT", oldPath));
                                }
                                else if (string.Equals(oldPath, newPath, StringComparison.OrdinalIgnoreCase))
                                {
                                    dwgRows.Add(("XREF", xrefName, "T", "PATH", "ALREADY_SET", oldPath));
                                }
                                else
                                {
                                    btr.UpgradeOpen();
                                    btr.PathName = newPath;
                                    var actual = btr.PathName ?? "";
                                    var status = string.Equals(actual, newPath, StringComparison.OrdinalIgnoreCase)
                                        ? "UPDATED"
                                        : "VERIFY_FAILED";
                                    dwgRows.Add(("XREF", xrefName, "T", "PATH", status, actual));
                                }
                            }

                            // 2) Delete layers + all objects on them across all non-XREF BlockTableRecords
                            var deleteLayerIds = new HashSet<ObjectId>();
                            var deleteIdToName = new Dictionary<ObjectId, string>();
                            var deleteActionPrefix = new Dictionary<string, string>(StringComparer.OrdinalIgnoreCase);

                            foreach (var layName in plan.Deletes)
                            {
                                if (!lt.Has(layName))
                                {
                                    dwgRows.Add(("DELETE", layName, "F", "NOT_FOUND", "T", ""));
                                    continue;
                                }
                                if (IsProtectedDeleteLayer(layName))
                                {
                                    dwgRows.Add(("DELETE", layName, "T", "SKIP_PROTECTED", "F", ""));
                                    continue;
                                }

                                var layId = lt[layName];
                                var ltr = (LayerTableRecord)tr.GetObject(layId, OpenMode.ForWrite);
                                var prefix = "";
                                if (db.Clayer == layId)
                                {
                                    EnsureZeroCurrent(db, tr, lt);
                                    prefix += "SWITCH_CLAYER;";
                                }
                                if (ltr.IsLocked)
                                {
                                    ltr.IsLocked = false;
                                    prefix += "UNLOCK;";
                                }
                                if (ltr.IsFrozen)
                                {
                                    ltr.IsFrozen = false;
                                }
                                deleteLayerIds.Add(layId);
                                deleteIdToName[layId] = layName;
                                deleteActionPrefix[layName] = prefix;
                            }

                            if (deleteLayerIds.Count > 0)
                            {
                                var vpFreezeIds = new ObjectIdCollection();
                                foreach (var id in deleteLayerIds) vpFreezeIds.Add(id);

                                foreach (ObjectId btrId in bt)
                                {
                                    var btr = (BlockTableRecord)tr.GetObject(btrId, OpenMode.ForRead);
                                    if (btr.IsFromExternalReference || btr.IsFromOverlayReference || btr.IsDependent)
                                        continue;

                                    var toErase = new List<ObjectId>();
                                    foreach (ObjectId entId in btr)
                                    {
                                        if (entId.IsErased) continue;
                                        var ent = tr.GetObject(entId, OpenMode.ForRead) as Entity;
                                        if (ent == null) continue;

                                        if (deleteLayerIds.Contains(ent.LayerId))
                                        {
                                            toErase.Add(entId);
                                            continue;
                                        }

                                        // Remove target layers from viewport per-VP freeze overrides so Purge succeeds.
                                        if (ent is Viewport vp)
                                        {
                                            bool hasVpFreeze = false;
                                            foreach (var delId in deleteLayerIds)
                                            {
                                                if (vp.IsLayerFrozenInViewport(delId))
                                                {
                                                    hasVpFreeze = true;
                                                    break;
                                                }
                                            }
                                            if (hasVpFreeze)
                                            {
                                                vp.UpgradeOpen();
                                                vp.ThawLayersInViewport(vpFreezeIds.GetEnumerator());
                                            }
                                        }
                                        else if (ent is BlockReference br && br.AttributeCollection.Count > 0)
                                        {
                                            foreach (ObjectId attId in br.AttributeCollection)
                                            {
                                                if (attId.IsErased) continue;
                                                var att = tr.GetObject(attId, OpenMode.ForRead) as AttributeReference;
                                                if (att != null && deleteLayerIds.Contains(att.LayerId))
                                                {
                                                    att.UpgradeOpen();
                                                    att.Erase(true);
                                                }
                                            }
                                        }
                                    }

                                    foreach (var entId in toErase)
                                    {
                                        if (entId.IsErased) continue;
                                        var ent = tr.GetObject(entId, OpenMode.ForWrite);
                                        ent.Erase(true);
                                    }
                                }

                                // Purge now-empty target layers.
                                var purgeCandidates = new ObjectIdCollection();
                                foreach (var id in deleteLayerIds) purgeCandidates.Add(id);
                                db.Purge(purgeCandidates);

                                var purgedSet = new HashSet<ObjectId>();
                                foreach (ObjectId id in purgeCandidates)
                                {
                                    var ltr = (LayerTableRecord)tr.GetObject(id, OpenMode.ForWrite);
                                    ltr.Erase(true);
                                    purgedSet.Add(id);
                                }

                                foreach (var kvp in deleteIdToName)
                                {
                                    var layId = kvp.Key;
                                    var layName = kvp.Value;
                                    var prefix = deleteActionPrefix[layName];
                                    if (purgedSet.Contains(layId))
                                    {
                                        dwgRows.Add(("DELETE", layName, "T", prefix + "FAST_DEL_OK;", "T", ""));
                                    }
                                    else
                                    {
                                        // Still referenced by something non-graphical (e.g. style/filter/AEC object);
                                        // flag so PowerShell falls back to AutoCAD's full -LAYDEL on this drawing.
                                        anyDeleteNeedsEditor = true;
                                        dwgRows.Add(("DELETE", layName, "T", prefix + "NEEDS_EDITOR_LAYDEL;", "F", ""));
                                    }
                                }
                            }

                            // 3) Freeze layers
                            foreach (var layName in plan.Freezes)
                            {
                                if (deleteSet.Contains(layName))
                                {
                                    dwgRows.Add(("FREEZE", layName, "?", "CONFLICT_DELETE_WINS", "?", ""));
                                    continue;
                                }
                                if (!lt.Has(layName))
                                {
                                    dwgRows.Add(("FREEZE", layName, "F", "NOT_FOUND", "?", ""));
                                    continue;
                                }
                                var layId = lt[layName];
                                var ltr = (LayerTableRecord)tr.GetObject(layId, OpenMode.ForRead);
                                if (ltr.IsFrozen)
                                {
                                    dwgRows.Add(("FREEZE", layName, "T", "SKIP_ALREADY_FROZEN", "T", ""));
                                    continue;
                                }
                                var action = "";
                                if (db.Clayer == layId)
                                {
                                    if (layName.Equals("0", StringComparison.OrdinalIgnoreCase) || !lt.Has("0"))
                                    {
                                        dwgRows.Add(("FREEZE", layName, "T", "SKIP_CANNOT_FREEZE_CURRENT", "F", "Layer is current and cannot be frozen."));
                                        continue;
                                    }
                                    EnsureZeroCurrent(db, tr, lt);
                                    action += "SWITCH_CLAYER;";
                                }
                                ltr.UpgradeOpen();
                                ltr.IsFrozen = true;
                                action += "FREEZE_FAST;";
                                dwgRows.Add(("FREEZE", layName, "T", action, ltr.IsFrozen ? "T" : "F", ""));
                            }

                            // 4) Thaw layers
                            foreach (var layName in plan.Thaws)
                            {
                                if (deleteSet.Contains(layName))
                                {
                                    dwgRows.Add(("THAW", layName, "?", "CONFLICT_DELETE_WINS", "?", ""));
                                    continue;
                                }
                                if (freezeSet.Contains(layName))
                                {
                                    dwgRows.Add(("THAW", layName, "?", "CONFLICT_FREEZE_WINS", "?", ""));
                                    continue;
                                }
                                if (!lt.Has(layName))
                                {
                                    dwgRows.Add(("THAW", layName, "F", "NOT_FOUND", "?", ""));
                                    continue;
                                }
                                var layId = lt[layName];
                                var ltr = (LayerTableRecord)tr.GetObject(layId, OpenMode.ForRead);
                                if (!ltr.IsFrozen)
                                {
                                    dwgRows.Add(("THAW", layName, "T", "SKIP_ALREADY_THAWED", "F", ""));
                                    continue;
                                }
                                ltr.UpgradeOpen();
                                ltr.IsFrozen = false;
                                dwgRows.Add(("THAW", layName, "T", "THAW_FAST;", ltr.IsFrozen ? "T" : "F", ""));
                            }

                            if (anyDeleteNeedsEditor)
                            {
                                // Abort transaction without modifying the DWG so the editor fallback runs cleanly.
                                tr.Abort();
                            }
                            else
                            {
                                tr.Commit();
                            }
                        }

                        if (!anyDeleteNeedsEditor)
                        {
                            var dir = Path.GetDirectoryName(dwgPath) ?? Path.GetTempPath();
                            tempSavePath = Path.Combine(dir, ".acies-tmp-" + Guid.NewGuid().ToString("N") + ".dwg");
                            db.SaveAs(tempSavePath, saveVersion);
                        }
                    }

                    if (!anyDeleteNeedsEditor && !string.IsNullOrEmpty(tempSavePath) && File.Exists(tempSavePath))
                    {
                        if (IsDwgOpenInAutoCad(dwgPath))
                        {
                            try { File.Delete(tempSavePath); } catch { }
                            tempSavePath = null;
                            LogRow(dwgPath, "SAVE", "<DWG_SAVE>", "T", "LOCKED_IN_AUTOCAD", "SAVE_FAILED", "Drawing is open in AutoCAD.");
                        }
                        else
                        {
                            var dir = Path.GetDirectoryName(dwgPath) ?? Path.GetTempPath();
                            var backupPath = Path.Combine(dir, ".acies-bak-" + Guid.NewGuid().ToString("N") + ".dwg");
                            try
                            {
                                File.Replace(tempSavePath, dwgPath, backupPath, ignoreMetadataErrors: true);
                            }
                            finally
                            {
                                try { if (File.Exists(backupPath)) File.Delete(backupPath); } catch { }
                            }
                            tempSavePath = null;
                            foreach (var r in dwgRows)
                            {
                                LogRow(dwgPath, r.opType, r.name, r.exists, r.action, r.result, r.detail);
                            }
                            LogRow(dwgPath, "SAVE", "<DWG_SAVE>", "T", "SAVEAS", "SAVE_OK", "");
                        }
                    }
                    else
                    {
                        foreach (var r in dwgRows)
                        {
                            LogRow(dwgPath, r.opType, r.name, r.exists, r.action, r.result, r.detail);
                        }
                        LogRow(dwgPath, "SAVE", "<DWG_SAVE>", "T", "SKIPPED_FOR_FALLBACK", "NEEDS_FALLBACK", "");
                    }
                }
                catch (System.Exception ex)
                {
                    if (!string.IsNullOrEmpty(tempSavePath))
                    {
                        try { if (File.Exists(tempSavePath)) File.Delete(tempSavePath); } catch { }
                    }
                    LogRow(dwgPath, "SAVE", "<DWG_SAVE>", "T", "SAVEAS_ERROR", "SAVE_FAILED", ex.Message);
                }
            }

            File.WriteAllLines(outPath, reportLines, utf8NoBom);
            File.WriteAllText(outPath + ".ready", "OK", utf8NoBom);
        }

        // -----------------------------------------------------------------
        // FAST SINGLE-SESSION XREF LIST (for ListDwgXrefs.ps1 / New Backgrounds)
        // -----------------------------------------------------------------
        [CommandMethod("ACIESXLSFASTLIST")]
        public static void FastListXrefs()
        {
            var listPath = Environment.GetEnvironmentVariable("ACIES_XLS_LIST_FILES");
            var outPath = Environment.GetEnvironmentVariable("ACIES_XLS_LIST_OUT");
            if (string.IsNullOrWhiteSpace(listPath) || string.IsNullOrWhiteSpace(outPath) || !File.Exists(listPath))
            {
                WriteProgress("PROGRESS: ERROR: Fast XREF list missing input/output paths.");
                return;
            }

            var utf8NoBom = new UTF8Encoding(false);
            var dwgs = File.ReadAllLines(listPath, Encoding.UTF8)
                .Select(l => (l ?? "").Trim())
                .Where(l => !string.IsNullOrEmpty(l) && File.Exists(l))
                .Select(Path.GetFullPath)
                .Distinct(StringComparer.OrdinalIgnoreCase)
                .ToList();

            var lines = new List<string>();
            for (int i = 0; i < dwgs.Count; i++)
            {
                var dwgPath = dwgs[i];
                WriteProgress($"PROGRESS: Reading XREFs from {Path.GetFileName(dwgPath)} ({i + 1} of {dwgs.Count})");
                lines.Add($"DWG\t{SafeField(dwgPath)}");
                try
                {
                    using (var db = new Database(false, true))
                    {
                        db.ReadDwgFile(dwgPath, FileOpenMode.OpenForReadAndAllShare, true, "");
                        db.CloseInput(true);

                        using (var tr = db.TransactionManager.StartTransaction())
                        {
                            var bt = (BlockTable)tr.GetObject(db.BlockTableId, OpenMode.ForRead);
                            var modelSpaceId = bt.Has(BlockTableRecord.ModelSpace)
                                ? bt[BlockTableRecord.ModelSpace]
                                : ObjectId.Null;

                            foreach (ObjectId btrId in bt)
                            {
                                var btr = (BlockTableRecord)tr.GetObject(btrId, OpenMode.ForRead);
                                if ((!btr.IsFromExternalReference && !btr.IsFromOverlayReference) || btr.IsDependent)
                                    continue;
                                var refPath = (btr.PathName ?? "").Trim();
                                if (string.IsNullOrEmpty(refPath))
                                    continue;

                                bool hasModel = false;
                                bool hasPaper = false;
                                bool hasBlock = false;
                                var refIds = btr.GetBlockReferenceIds(true, false);
                                foreach (ObjectId refId in refIds)
                                {
                                    if (refId.IsErased) continue;
                                    var br = tr.GetObject(refId, OpenMode.ForRead) as BlockReference;
                                    if (br == null) continue;
                                    if (br.OwnerId == modelSpaceId)
                                    {
                                        hasModel = true;
                                    }
                                    else
                                    {
                                        var ownerBtr = tr.GetObject(br.OwnerId, OpenMode.ForRead) as BlockTableRecord;
                                        if (ownerBtr != null && ownerBtr.IsLayout)
                                        {
                                            hasPaper = true;
                                        }
                                        else
                                        {
                                            // Nested inside a user block: report separately so callers don't
                                            // misclassify a modelspace block-wrapped background as Paper Space.
                                            hasBlock = true;
                                        }
                                    }
                                }

                                string spaceTag = (hasModel && hasPaper) ? "both"
                                    : hasModel ? "model"
                                    : hasPaper ? "paper"
                                    : hasBlock ? "block"
                                    : "uninserted";

                                lines.Add($"REF\t{SafeField(dwgPath)}\t{SafeField(btr.Name)}\t{SafeField(refPath)}\t{spaceTag}");
                            }
                            tr.Commit();
                        }
                    }
                }
                catch (System.Exception ex)
                {
                    lines.Add($"FAIL\t{SafeField(dwgPath)}\t{SafeField(ex.Message)}");
                }
            }

            File.WriteAllLines(outPath, lines, utf8NoBom);
            File.WriteAllText(outPath + ".ready", "OK", utf8NoBom);
        }

        // -----------------------------------------------------------------
        // FAST SINGLE-SESSION PLOT PREFLIGHT (OLE2FRAME inspection for PlotDWGs.ps1)
        // -----------------------------------------------------------------
        [CommandMethod("ACIESXLSFASTPLOTPREFLIGHT")]
        public static void FastPlotPreflight()
        {
            var listPath = Environment.GetEnvironmentVariable("ACIES_XLS_PREFLIGHT_FILES");
            var outPath = Environment.GetEnvironmentVariable("ACIES_XLS_PREFLIGHT_OUT");
            if (string.IsNullOrWhiteSpace(listPath) || string.IsNullOrWhiteSpace(outPath) || !File.Exists(listPath))
            {
                WriteProgress("PROGRESS: ERROR: Fast plot preflight missing input/output paths.");
                return;
            }

            var utf8NoBom = new UTF8Encoding(false);
            var dwgs = File.ReadAllLines(listPath, Encoding.UTF8)
                .Select(l => (l ?? "").Trim())
                .Where(l => !string.IsNullOrEmpty(l) && File.Exists(l))
                .ToList();

            var lines = new List<string>();
            foreach (var dwgPath in dwgs)
            {
                try
                {
                    using (var db = new Database(false, true))
                    {
                        db.ReadDwgFile(dwgPath, FileOpenMode.OpenForReadAndAllShare, true, "");
                        db.CloseInput(true);

                        int oleCount = 0;
                        using (var tr = db.TransactionManager.StartTransaction())
                        {
                            var bt = (BlockTable)tr.GetObject(db.BlockTableId, OpenMode.ForRead);
                            foreach (ObjectId btrId in bt)
                            {
                                var btr = (BlockTableRecord)tr.GetObject(btrId, OpenMode.ForRead);
                                if (!btr.IsLayout) continue;
                                foreach (ObjectId entId in btr)
                                {
                                    if (entId.IsErased) continue;
                                    if (entId.ObjectClass != null &&
                                        string.Equals(entId.ObjectClass.DxfName, "OLE2FRAME", StringComparison.OrdinalIgnoreCase))
                                    {
                                        var ole = tr.GetObject(entId, OpenMode.ForRead) as Ole2Frame;
                                        if (ole != null &&
                                            !string.IsNullOrEmpty(ole.UserType) &&
                                            ole.UserType.IndexOf("EXCEL", StringComparison.OrdinalIgnoreCase) >= 0)
                                        {
                                            oleCount++;
                                        }
                                    }
                                }
                            }
                            tr.Commit();
                        }
                        lines.Add($"PREFLIGHT\t{SafeField(dwgPath)}\t{oleCount}");
                    }
                }
                catch (System.Exception ex)
                {
                    lines.Add($"FAIL\t{SafeField(dwgPath)}\t{SafeField(ex.Message)}");
                }
            }

            File.WriteAllLines(outPath, lines, utf8NoBom);
            File.WriteAllText(outPath + ".ready", "OK", utf8NoBom);
        }
    }
}
