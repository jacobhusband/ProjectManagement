using System;
using System.Collections.Generic;
using System.IO;
using Autodesk.AutoCAD.ApplicationServices.Core;
using Autodesk.AutoCAD.Colors;
using Autodesk.AutoCAD.DatabaseServices;
using Autodesk.AutoCAD.Runtime;

namespace Acies.PrepareXrefs
{
    /// <summary>
    /// Copies layer states (color, off, frozen, locked, plot, lineweight, transparency,
    /// and matching linetype) from the existing background DWG onto matching layers in the
    /// prepared replacement DWG. Any new layer not present in the existing background is
    /// colored ACI Green (3) so engineers can spot newly added layers immediately.
    /// </summary>
    public class LayerStateMatcherCommands
    {
        private sealed class LayerSnapshot
        {
            public Color Color;
            public bool IsOff;
            public bool IsFrozen;
            public bool IsLocked;
            public bool IsPlottable;
            public LineWeight LineWeight;
            public Transparency Transparency;
            public string LinetypeName;
        }

        private static bool ShouldSkipLayer(string name)
        {
            if (string.IsNullOrWhiteSpace(name)) return true;
            var trimmed = name.Trim();
            if (trimmed.Equals("0", StringComparison.OrdinalIgnoreCase)) return true;
            if (trimmed.Equals("Defpoints", StringComparison.OrdinalIgnoreCase)) return true;
            if (trimmed.Contains("|")) return true;
            return false;
        }

        private static Color CloneColorForDatabase(Color source)
        {
            if (source == null) return Color.FromColorIndex(ColorMethod.ByAci, 7);
            switch (source.ColorMethod)
            {
                case ColorMethod.ByAci:
                    return Color.FromColorIndex(ColorMethod.ByAci, source.ColorIndex);
                case ColorMethod.ByColor:
                    return Color.FromRgb(source.Red, source.Green, source.Blue);
                case ColorMethod.ByBlock:
                    return Color.FromColorIndex(ColorMethod.ByBlock, 0);
                case ColorMethod.ByLayer:
                    return Color.FromColorIndex(ColorMethod.ByLayer, 256);
                default:
                    if (source.IsByAci)
                        return Color.FromColorIndex(ColorMethod.ByAci, source.ColorIndex);
                    return Color.FromRgb(source.Red, source.Green, source.Blue);
            }
        }

        private static Dictionary<string, LayerSnapshot> ReadExistingLayers(string existingPath)
        {
            var snapshots = new Dictionary<string, LayerSnapshot>(StringComparer.OrdinalIgnoreCase);
            using (var sourceDb = new Database(false, true))
            {
                sourceDb.ReadDwgFile(existingPath, FileOpenMode.OpenForReadAndAllShare, true, "");
                sourceDb.CloseInput(true);
                using (var tr = sourceDb.TransactionManager.StartTransaction())
                {
                    var lt = (LayerTable)tr.GetObject(sourceDb.LayerTableId, OpenMode.ForRead);
                    foreach (ObjectId layerId in lt)
                    {
                        var ltr = tr.GetObject(layerId, OpenMode.ForRead) as LayerTableRecord;
                        if (ltr == null || ShouldSkipLayer(ltr.Name)) continue;

                        string linetypeName = "";
                        if (!ltr.LinetypeObjectId.IsNull)
                        {
                            var ltt = tr.GetObject(ltr.LinetypeObjectId, OpenMode.ForRead) as LinetypeTableRecord;
                            if (ltt != null) linetypeName = ltt.Name ?? "";
                        }

                        snapshots[ltr.Name] = new LayerSnapshot
                        {
                            Color = CloneColorForDatabase(ltr.Color),
                            IsOff = ltr.IsOff,
                            IsFrozen = ltr.IsFrozen,
                            IsLocked = ltr.IsLocked,
                            IsPlottable = ltr.IsPlottable,
                            LineWeight = ltr.LineWeight,
                            Transparency = ltr.Transparency,
                            LinetypeName = linetypeName,
                        };
                    }
                    tr.Commit();
                }
            }
            return snapshots;
        }

        private static void EnsureLayerZeroCurrent(Database db, Transaction tr, LayerTable lt)
        {
            if (!lt.Has("0")) return;
            var zeroId = lt["0"];
            var zero = tr.GetObject(zeroId, OpenMode.ForWrite) as LayerTableRecord;
            if (zero != null)
            {
                zero.IsFrozen = false;
                zero.IsLocked = false;
                zero.IsOff = false;
            }
            db.Clayer = zeroId;
        }

        [CommandMethod("MATCHLAYERSTATE")]
        public static void MatchLayerState()
        {
            var doc = Application.DocumentManager.MdiActiveDocument;
            if (doc == null) return;
            var ed = doc.Editor;
            var existingPath = Environment.GetEnvironmentVariable("ACIES_EXISTING_XREF_PATH");
            if (string.IsNullOrWhiteSpace(existingPath) || !File.Exists(existingPath))
            {
                return;
            }

            try
            {
                var fullExisting = Path.GetFullPath(existingPath);
                var currentPath = doc.Database.Filename;
                if (!string.IsNullOrWhiteSpace(currentPath) &&
                    string.Equals(Path.GetFullPath(currentPath), fullExisting, StringComparison.OrdinalIgnoreCase))
                {
                    return;
                }

                var existingLayers = ReadExistingLayers(fullExisting);
                var db = doc.Database;
                int matchedCount = 0;
                int newCount = 0;
                var sampleNewLayers = new List<string>();
                var greenColor = Color.FromColorIndex(ColorMethod.ByAci, 3);

                using (var tr = db.TransactionManager.StartTransaction())
                {
                    var lt = (LayerTable)tr.GetObject(db.LayerTableId, OpenMode.ForRead);
                    var linetypeTable = (LinetypeTable)tr.GetObject(db.LinetypeTableId, OpenMode.ForRead);

                    foreach (ObjectId layerId in lt)
                    {
                        var ltr = tr.GetObject(layerId, OpenMode.ForRead) as LayerTableRecord;
                        if (ltr == null || ShouldSkipLayer(ltr.Name)) continue;

                        if (existingLayers.TryGetValue(ltr.Name, out var snap))
                        {
                            ltr.UpgradeOpen();
                            if (snap.IsFrozen && db.Clayer == layerId)
                            {
                                EnsureLayerZeroCurrent(db, tr, lt);
                            }
                            try { ltr.Color = CloneColorForDatabase(snap.Color); }
                            catch (System.Exception) { }
                            try { ltr.IsOff = snap.IsOff; }
                            catch (System.Exception) { }
                            try { ltr.IsFrozen = snap.IsFrozen; }
                            catch (System.Exception) { }
                            try { ltr.IsPlottable = snap.IsPlottable; }
                            catch (System.Exception) { }
                            try { ltr.LineWeight = snap.LineWeight; }
                            catch (System.Exception) { }
                            try { ltr.Transparency = snap.Transparency; }
                            catch (System.Exception) { }
                            if (!string.IsNullOrWhiteSpace(snap.LinetypeName) && linetypeTable.Has(snap.LinetypeName))
                            {
                                try { ltr.LinetypeObjectId = linetypeTable[snap.LinetypeName]; }
                                catch (System.Exception) { }
                            }
                            try { ltr.IsLocked = snap.IsLocked; }
                            catch (System.Exception) { }
                            matchedCount++;
                        }
                        else
                        {
                            ltr.UpgradeOpen();
                            try { ltr.Color = greenColor; }
                            catch (System.Exception) { }
                            try { ltr.IsOff = false; }
                            catch (System.Exception) { }
                            if (db.Clayer != layerId)
                            {
                                try { ltr.IsFrozen = false; }
                                catch (System.Exception) { }
                            }
                            try { ltr.IsLocked = false; }
                            catch (System.Exception) { }
                            newCount++;
                            if (sampleNewLayers.Count < 10)
                            {
                                sampleNewLayers.Add(ltr.Name);
                            }
                        }
                    }

                    tr.Commit();
                }

                var msg = "Matched " + matchedCount + " existing layer state(s); colored " + newCount + " new layer(s) green (ACI 3)";
                if (sampleNewLayers.Count > 0)
                {
                    msg += " (" + string.Join(", ", sampleNewLayers) + (newCount > sampleNewLayers.Count ? ", ..." : "") + ")";
                }
                ed.WriteMessage("\nPROGRESS: " + msg + ".\n");
            }
            catch (System.Exception ex)
            {
                ed.WriteMessage("\nPROGRESS: WARNING: Could not match layer state from existing background: " + ex.Message + "\n");
            }
        }
    }
}
