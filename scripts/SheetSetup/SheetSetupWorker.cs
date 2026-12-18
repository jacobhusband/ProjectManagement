using System;
using System.Collections.Generic;
using System.Globalization;
using System.IO;
using System.Linq;
using System.Runtime.Serialization;
using System.Runtime.Serialization.Json;
using System.Text;
using System.Text.RegularExpressions;
using Autodesk.AutoCAD.ApplicationServices.Core;
using Autodesk.AutoCAD.Colors;
using Autodesk.AutoCAD.DatabaseServices;
using Autodesk.AutoCAD.Geometry;
using Autodesk.AutoCAD.Runtime;

namespace Acies.SheetSetup
{
    [DataContract]
    public sealed class SheetSetupRequest
    {
        [DataMember(Name = "targetDwg")] public string TargetDwg { get; set; }
        [DataMember(Name = "sheetNumber")] public string SheetNumber { get; set; }
        [DataMember(Name = "sheetTitle")] public string SheetTitle { get; set; }
        [DataMember(Name = "planTitle")] public string PlanTitle { get; set; }
        [DataMember(Name = "detailNumber")] public string DetailNumber { get; set; }
        [DataMember(Name = "projectNumber")] public string ProjectNumber { get; set; }
        [DataMember(Name = "projectName")] public string ProjectName { get; set; }
        [DataMember(Name = "projectAddress")] public string ProjectAddress { get; set; }
        [DataMember(Name = "issueDate")] public string IssueDate { get; set; }
        [DataMember(Name = "titleBlockXrefPath")] public string TitleBlockXrefPath { get; set; }
        [DataMember(Name = "titleBarBlock")] public string TitleBarBlock { get; set; }
        [DataMember(Name = "xrefLayer")] public string XrefLayer { get; set; }
        [DataMember(Name = "viewportLayer")] public string ViewportLayer { get; set; }
        [DataMember(Name = "reserveNotesColumn")] public bool ReserveNotesColumn { get; set; }
        [DataMember(Name = "placeNotesTitleBar")] public bool PlaceNotesTitleBar { get; set; }
        [DataMember(Name = "defaultSheetWidth")] public double DefaultSheetWidth { get; set; }
        [DataMember(Name = "defaultSheetHeight")] public double DefaultSheetHeight { get; set; }
        [DataMember(Name = "xrefs")] public List<XrefAttachSpec> Xrefs { get; set; }
    }

    [DataContract]
    public sealed class XrefAttachSpec
    {
        [DataMember(Name = "path")] public string Path { get; set; }
        [DataMember(Name = "blockName")] public string BlockName { get; set; }
        [DataMember(Name = "layer")] public string Layer { get; set; }
        [DataMember(Name = "overlay")] public bool Overlay { get; set; } = true;
        [DataMember(Name = "insertX")] public double InsertX { get; set; }
        [DataMember(Name = "insertY")] public double InsertY { get; set; }
    }

    [DataContract]
    public sealed class SheetSetupResult
    {
        [DataMember(Name = "success")] public bool Success { get; set; }
        [DataMember(Name = "targetDwg")] public string TargetDwg { get; set; }
        [DataMember(Name = "layoutName")] public string LayoutName { get; set; }
        [DataMember(Name = "sheetNumber")] public string SheetNumber { get; set; }
        [DataMember(Name = "sheetTitle")] public string SheetTitle { get; set; }
        [DataMember(Name = "scaleLabel")] public string ScaleLabel { get; set; }
        [DataMember(Name = "customScale")] public double CustomScale { get; set; }
        [DataMember(Name = "sheetWidth")] public double SheetWidth { get; set; }
        [DataMember(Name = "sheetHeight")] public double SheetHeight { get; set; }
        [DataMember(Name = "viewportCenter")] public double[] ViewportCenter { get; set; }
        [DataMember(Name = "viewportSize")] public double[] ViewportSize { get; set; }
        [DataMember(Name = "attachedXrefs")] public List<string> AttachedXrefs { get; set; } = new List<string>();
        [DataMember(Name = "updatedTitleFields")] public List<string> UpdatedTitleFields { get; set; } = new List<string>();
        [DataMember(Name = "placedTitleBars")] public List<string> PlacedTitleBars { get; set; } = new List<string>();
        [DataMember(Name = "warnings")] public List<string> Warnings { get; set; } = new List<string>();
        [DataMember(Name = "error")] public string Error { get; set; }
    }

    [DataContract]
    public sealed class SheetSetupBatchRequest
    {
        [DataMember(Name = "items")] public List<SheetSetupRequest> Items { get; set; } = new List<SheetSetupRequest>();
    }

    [DataContract]
    public sealed class SheetSetupBatchResult
    {
        [DataMember(Name = "results")] public List<SheetSetupResult> Results { get; set; } = new List<SheetSetupResult>();
    }

    internal struct StandardScale
    {
        public string Label;
        public double Ratio; // Paper inches per model inch
        public StandardScale(string label, double ratio) { Label = label; Ratio = ratio; }
    }

    public partial class Commands
    {
        private static readonly StandardScale[] ArchScalesInches = new[]
        {
            new StandardScale("1/4\"=1'-0\"", 1.0 / 48.0),
            new StandardScale("3/16\"=1'-0\"", 1.0 / 64.0),
            new StandardScale("1/8\"=1'-0\"", 1.0 / 96.0),
            new StandardScale("3/32\"=1'-0\"", 1.0 / 128.0),
            new StandardScale("1/16\"=1'-0\"", 1.0 / 192.0),
            new StandardScale("1\"=20'-0\"", 1.0 / 240.0),
            new StandardScale("1\"=30'-0\"", 1.0 / 360.0),
            new StandardScale("1\"=40'-0\"", 1.0 / 480.0),
        };

        private static readonly Regex SheetCodeRegex = new Regex(
            @"^E[\-_]?\d{1,3}(?:\.\d{1,2})?$",
            RegexOptions.IgnoreCase | RegexOptions.Compiled);

        private static readonly Regex MTextFormatWrapperRegex = new Regex(
            @"^(\{\\[^;]+;)(.*)(\})$",
            RegexOptions.Singleline | RegexOptions.Compiled);

        private static readonly string[] SheetTitleKeywords = new[]
        {
            "POWER PLAN", "LIGHTING PLAN", "ELECTRICAL", "HVAC", "ROOF PLAN",
            "COVER SHEET", "SPECIFICATION", "SCHEDULES", "SINGLE LINE", "DETAILS",
            "ENERGY COMPLIANCE", "TITLE 24", "DEMOLITION", "SITE PLAN"
        };

        private static readonly HashSet<string> SheetNoAttrTags = new HashSet<string>(StringComparer.OrdinalIgnoreCase)
        {
            "SHEET_NO", "SHEET_NUM", "SHEETNUMBER", "SHT_NO", "SHT_NUM", "DWG_NO", "SHEET"
        };

        private static readonly HashSet<string> SheetTitleAttrTags = new HashSet<string>(StringComparer.OrdinalIgnoreCase)
        {
            "SHEET_TITLE", "SHEETTITLE", "DRAWING_TITLE", "DWGTITLE", "TITLE", "TITLE1", "SHT_TITLE"
        };

        private static readonly HashSet<string> ProjectNoAttrTags = new HashSet<string>(StringComparer.OrdinalIgnoreCase)
        {
            "PROJECT_NO", "PROJ_NO", "JOB_NO", "PROJECT_NUMBER"
        };

        private static readonly HashSet<string> ProjectNameAttrTags = new HashSet<string>(StringComparer.OrdinalIgnoreCase)
        {
            "PROJECT_NAME", "PROJ_NAME", "PROJECT"
        };

        [CommandMethod("ACIESSHEETSETUP")]
        public static void RunSheetSetup()
        {
            var doc = Application.DocumentManager.MdiActiveDocument;
            var ed = doc.Editor;
            var planPath = Environment.GetEnvironmentVariable("ACIES_SHEET_SETUP_PLAN");
            var resultPath = Environment.GetEnvironmentVariable("ACIES_SHEET_SETUP_RESULT");
            var outputDwgPath = Environment.GetEnvironmentVariable("ACIES_SHEET_SETUP_OUTPUT");

            var result = new SheetSetupResult();
            try
            {
                if (string.IsNullOrWhiteSpace(planPath) || !File.Exists(planPath))
                    throw new FileNotFoundException("ACIES_SHEET_SETUP_PLAN file not found.", planPath ?? "");

                var req = ReadJson<SheetSetupRequest>(planPath);
                if (req == null)
                    throw new InvalidOperationException("Sheet setup request JSON was empty.");

                result.TargetDwg = string.IsNullOrWhiteSpace(req.TargetDwg) ? doc.Database.Filename : req.TargetDwg;
                result.SheetNumber = (req.SheetNumber ?? "").Trim();
                result.SheetTitle = (req.SheetTitle ?? "").Trim();

                ed.WriteMessage($"\nPROGRESS: Configuring sheet {result.SheetNumber} ({Path.GetFileName(result.TargetDwg)})...\n");
                ExecuteOnDatabase(doc.Database, req, result, ed);

                // Save to a separate staging DWG because Core Console holds an exclusive lock on the /i drawing.
                string savePath = !string.IsNullOrWhiteSpace(outputDwgPath)
                    ? outputDwgPath
                    : Path.Combine(Path.GetTempPath(), "acies-sheetsetup-out-" + Guid.NewGuid().ToString("N") + ".dwg");
                doc.Database.SaveAs(savePath, DwgVersion.Current);
                result.Success = true;
                ed.WriteMessage($"\nACIES_SHEET_SETUP_OK: {result.SheetNumber} | Scale={result.ScaleLabel} | Xrefs={result.AttachedXrefs.Count}\n");
            }
            catch (System.Exception ex)
            {
                result.Success = false;
                result.Error = ex.Message;
                ed.WriteMessage($"\nPROGRESS: ERROR: Sheet setup failed: {ex.Message}\n");
            }
            finally
            {
                if (!string.IsNullOrWhiteSpace(resultPath))
                {
                    try
                    {
                        WriteJson(resultPath, result);
                        if (result.Success)
                            File.WriteAllText(resultPath + ".ready", "ok");
                    }
                    catch (System.Exception writeErr)
                    {
                        ed.WriteMessage($"\nPROGRESS: ERROR: Could not write result JSON: {writeErr.Message}\n");
                    }
                }
            }
        }

        [CommandMethod("ACIESSHEETSETUPBATCH")]
        public static void RunSheetSetupBatch()
        {
            var doc = Application.DocumentManager.MdiActiveDocument;
            var ed = doc.Editor;
            var batchPlanPath = Environment.GetEnvironmentVariable("ACIES_SHEET_SETUP_BATCH_PLAN");
            var batchResultPath = Environment.GetEnvironmentVariable("ACIES_SHEET_SETUP_BATCH_RESULT");
            var batchOut = new SheetSetupBatchResult();

            try
            {
                if (string.IsNullOrWhiteSpace(batchPlanPath) || !File.Exists(batchPlanPath))
                    throw new FileNotFoundException("ACIES_SHEET_SETUP_BATCH_PLAN file not found.", batchPlanPath ?? "");

                var batchReq = ReadJson<SheetSetupBatchRequest>(batchPlanPath);
                var items = batchReq?.Items ?? new List<SheetSetupRequest>();
                var prevWorkingDb = HostApplicationServices.WorkingDatabase;

                for (int i = 0; i < items.Count; i++)
                {
                    var req = items[i];
                    var res = new SheetSetupResult
                    {
                        TargetDwg = req?.TargetDwg ?? "",
                        SheetNumber = (req?.SheetNumber ?? "").Trim(),
                        SheetTitle = (req?.SheetTitle ?? "").Trim(),
                    };

                    string tempSavePath = null;
                    try
                    {
                        if (req == null || string.IsNullOrWhiteSpace(req.TargetDwg) || !File.Exists(req.TargetDwg))
                            throw new FileNotFoundException("Target DWG not found.", req?.TargetDwg ?? "");

                        ed.WriteMessage($"\nPROGRESS: Configuring sheet {i + 1} of {items.Count}: {res.SheetNumber} ({Path.GetFileName(req.TargetDwg)})...\n");
                        using (var db = new Database(false, true))
                        {
                            db.ReadDwgFile(req.TargetDwg, FileOpenMode.OpenForReadAndAllShare, true, "");
                            db.CloseInput(true);

                            try
                            {
                                HostApplicationServices.WorkingDatabase = db;
                                ExecuteOnDatabase(db, req, res, ed);
                            }
                            finally
                            {
                                HostApplicationServices.WorkingDatabase = prevWorkingDb;
                            }

                            var dir = Path.GetDirectoryName(req.TargetDwg) ?? Path.GetTempPath();
                            tempSavePath = Path.Combine(dir, ".acies-sheetsetup-" + Guid.NewGuid().ToString("N") + ".dwg");
                            db.SaveAs(tempSavePath, DwgVersion.Current);
                        }

                        if (!string.IsNullOrEmpty(tempSavePath) && File.Exists(tempSavePath))
                        {
                            File.Copy(tempSavePath, req.TargetDwg, true);
                            try { File.Delete(tempSavePath); } catch { }
                            tempSavePath = null;
                        }

                        res.Success = true;
                        ed.WriteMessage($"\nACIES_SHEET_SETUP_OK: {res.SheetNumber} | Scale={res.ScaleLabel} | Xrefs={res.AttachedXrefs.Count}\n");
                    }
                    catch (System.Exception ex)
                    {
                        HostApplicationServices.WorkingDatabase = prevWorkingDb;
                        if (!string.IsNullOrEmpty(tempSavePath))
                        {
                            try { if (File.Exists(tempSavePath)) File.Delete(tempSavePath); } catch { }
                        }
                        res.Success = false;
                        res.Error = ex.Message;
                        ed.WriteMessage($"\nPROGRESS: ERROR: Sheet setup failed for {res.SheetNumber}: {ex.Message}\n");
                    }

                    batchOut.Results.Add(res);
                }
            }
            catch (System.Exception ex)
            {
                ed.WriteMessage($"\nPROGRESS: ERROR: Batch sheet setup failed: {ex.Message}\n");
            }
            finally
            {
                if (!string.IsNullOrWhiteSpace(batchResultPath))
                {
                    try
                    {
                        WriteJson(batchResultPath, batchOut);
                        File.WriteAllText(batchResultPath + ".ready", "ok");
                    }
                    catch (System.Exception writeErr)
                    {
                        ed.WriteMessage($"\nPROGRESS: ERROR: Could not write batch result JSON: {writeErr.Message}\n");
                    }
                }
            }
        }

        private static void ExecuteOnDatabase(Database db, SheetSetupRequest req, SheetSetupResult res, Autodesk.AutoCAD.EditorInput.Editor ed)
        {
            string xrefLayer = string.IsNullOrWhiteSpace(req.XrefLayer) ? "X-ARCH" : req.XrefLayer.Trim();
            string vpLayer = string.IsNullOrWhiteSpace(req.ViewportLayer) ? "DEFPOINTS" : req.ViewportLayer.Trim();
            string titleBarBlock = string.IsNullOrWhiteSpace(req.TitleBarBlock) ? "Anno-Title-R" : req.TitleBarBlock.Trim();
            string planTitle = string.IsNullOrWhiteSpace(req.PlanTitle) ? (req.SheetTitle ?? "ELECTRICAL PLAN") : req.PlanTitle.Trim();
            string detailNo = string.IsNullOrWhiteSpace(req.DetailNumber) ? "1" : req.DetailNumber.Trim();

            using (var tr = db.TransactionManager.StartTransaction())
            {
                EnsureLayer(db, tr, xrefLayer, 8, isPlottable: true);
                EnsureLayer(db, tr, vpLayer, 7, isPlottable: false);

                // 1. Resolve target Paper Space layout (first non-Model layout)
                var layoutDict = (DBDictionary)tr.GetObject(db.LayoutDictionaryId, OpenMode.ForRead);
                Layout targetLayout = null;
                string oldLayoutName = null;
                foreach (DBDictionaryEntry entry in layoutDict)
                {
                    if (string.Equals(entry.Key, "Model", StringComparison.OrdinalIgnoreCase)) continue;
                    var cand = (Layout)tr.GetObject(entry.Value, OpenMode.ForRead);
                    if (targetLayout == null || cand.TabOrder < targetLayout.TabOrder)
                    {
                        targetLayout = cand;
                        oldLayoutName = entry.Key;
                    }
                }
                if (targetLayout == null)
                    throw new InvalidOperationException("Drawing has no Paper Space layout.");

                var psBtr = (BlockTableRecord)tr.GetObject(targetLayout.BlockTableRecordId, OpenMode.ForWrite);
                var bt = (BlockTable)tr.GetObject(db.BlockTableId, OpenMode.ForRead);
                var msBtr = (BlockTableRecord)tr.GetObject(bt[BlockTableRecord.ModelSpace], OpenMode.ForWrite);

                // 2. Normalize Title Block Xref (x-TB / x_TB) & measure active sheet boundary
                Extents3d tbExtents = ResolveAndNormalizeTitleBlock(db, tr, bt, psBtr, req, res);
                double sheetMinX = tbExtents.MinPoint.X;
                double sheetMinY = tbExtents.MinPoint.Y;
                double sheetMaxX = tbExtents.MaxPoint.X;
                double sheetMaxY = tbExtents.MaxPoint.Y;
                double sheetW = sheetMaxX - sheetMinX;
                double sheetH = sheetMaxY - sheetMinY;
                res.SheetWidth = Math.Round(sheetW, 3);
                res.SheetHeight = Math.Round(sheetH, 3);

                // 3. Attach Architectural Xrefs into Model Space
                var attachedRefIds = new List<ObjectId>();
                var attachedXrefFiles = new List<string>();
                if (req.Xrefs != null && req.Xrefs.Count > 0)
                {
                    foreach (var xspec in req.Xrefs)
                    {
                        if (xspec == null || string.IsNullOrWhiteSpace(xspec.Path)) continue;
                        string attachPath = xspec.Path.Trim();
                        string bName = string.IsNullOrWhiteSpace(xspec.BlockName)
                            ? SanitizeBlockName(Path.GetFileNameWithoutExtension(attachPath))
                            : SanitizeBlockName(xspec.BlockName);
                        string layer = string.IsNullOrWhiteSpace(xspec.Layer) ? xrefLayer : xspec.Layer.Trim();
                        EnsureLayer(db, tr, layer, 8, isPlottable: true);

                        ObjectId xrefBtrId = AttachOrReuseXref(db, tr, bt, attachPath, bName, xspec.Overlay);
                        if (xrefBtrId.IsNull)
                        {
                            res.Warnings.Add($"Could not attach Xref: {attachPath}");
                            continue;
                        }

                        // Reuse existing modelspace insert for this Xref if present, else create at insert point
                        BlockReference existingRef = FindBlockRefInSpace(tr, msBtr, xrefBtrId);
                        if (existingRef == null)
                        {
                            var br = new BlockReference(new Point3d(xspec.InsertX, xspec.InsertY, 0.0), xrefBtrId)
                            {
                                Layer = layer
                            };
                            ObjectId brId = msBtr.AppendEntity(br);
                            tr.AddNewlyCreatedDBObject(br, true);
                            attachedRefIds.Add(brId);
                        }
                        else
                        {
                            existingRef.UpgradeOpen();
                            existingRef.Layer = layer;
                            attachedRefIds.Add(existingRef.ObjectId);
                        }

                        res.AttachedXrefs.Add(attachPath);
                        string absXref = ResolveRelativeToDwg(db.Filename, req.TargetDwg, attachPath);
                        if (!string.IsNullOrEmpty(absXref) && File.Exists(absXref))
                            attachedXrefFiles.Add(absXref);
                    }
                }

                // 4. Compute clean architectural footprint strictly from attached Xref(s)
                bool hasFootprint = TryComputeXrefFootprint(db, tr, attachedRefIds, attachedXrefFiles, out Extents3d footprint, out bool isFeetUnits);

                // 5. Compute safe Paper Space drawing zone inside title block
                double leftMargin = Math.Max(1.0, sheetW * 0.03);
                double rightTitleStrip = Math.Max(4.2, sheetW * 0.13);
                double notesReserve = req.ReserveNotesColumn ? Math.Min(6.5, sheetW * 0.17) : 0.0;
                double topMargin = Math.Max(0.85, sheetH * 0.035);
                double bottomMargin = Math.Max(1.85, sheetH * 0.075); // Room for Anno-Title-R

                double safeMinX = sheetMinX + leftMargin;
                double safeMaxX = sheetMaxX - rightTitleStrip - notesReserve;
                double safeMinY = sheetMinY + bottomMargin;
                double safeMaxY = sheetMaxY - topMargin;

                if (safeMaxX - safeMinX < 8.0)
                {
                    safeMaxX = sheetMaxX - rightTitleStrip;
                    notesReserve = 0.0;
                }
                double safeW = Math.Max(6.0, safeMaxX - safeMinX);
                double safeH = Math.Max(6.0, safeMaxY - safeMinY);
                double safeCenterX = (safeMinX + safeMaxX) * 0.5;
                double safeCenterY = (safeMinY + safeMaxY) * 0.5;

                // 6. Pick optimal standard architectural scale & place/lock Paper Space Viewport
                string chosenScaleLabel = "1/8\"=1'-0\"";
                double chosenScale = 1.0 / 96.0;
                double vpW = safeW * 0.94;
                double vpH = safeH * 0.94;
                Point3d targetCenter = Point3d.Origin;

                if (hasFootprint)
                {
                    double fpW = Math.Max(1.0, footprint.MaxPoint.X - footprint.MinPoint.X);
                    double fpH = Math.Max(1.0, footprint.MaxPoint.Y - footprint.MinPoint.Y);
                    targetCenter = new Point3d(
                        (footprint.MinPoint.X + footprint.MaxPoint.X) * 0.5,
                        (footprint.MinPoint.Y + footprint.MaxPoint.Y) * 0.5,
                        0.0);

                    double unitFactor = isFeetUnits ? 12.0 : 1.0; // model unit -> inches
                    bool matchedStd = false;
                    foreach (var sc in ArchScalesInches)
                    {
                        double effScale = sc.Ratio * unitFactor;
                        if (fpW * effScale <= safeW * 0.92 && fpH * effScale <= safeH * 0.92)
                        {
                            chosenScaleLabel = sc.Label;
                            chosenScale = effScale;
                            matchedStd = true;
                            break;
                        }
                    }

                    if (!matchedStd)
                    {
                        double fitScale = Math.Min((safeW * 0.90) / fpW, (safeH * 0.90) / fpH);
                        chosenScale = fitScale;
                        chosenScaleLabel = "NTS (FIT)";
                        res.Warnings.Add("Building footprint exceeds 1\"=40'-0\" inside single sheet; consider splitting into Area A / Area B.");
                    }

                    vpW = Math.Min(safeW, Math.Max(fpW * chosenScale * 1.06, safeW * 0.55));
                    vpH = Math.Min(safeH, Math.Max(fpH * chosenScale * 1.06, safeH * 0.55));
                }
                else
                {
                    res.Warnings.Add("No architectural Xref geometry found; placed default centered viewport at 1/8\"=1'-0\".");
                }

                Viewport vp = FindOrCreateModelViewport(tr, psBtr, vpLayer);
                vp.CenterPoint = new Point3d(safeCenterX, safeCenterY, 0.0);
                vp.Width = vpW;
                vp.Height = vpH;
                vp.ViewDirection = Vector3d.ZAxis;
                vp.ViewTarget = targetCenter;
                vp.ViewCenter = Point2d.Origin;
                vp.CustomScale = chosenScale;
                vp.On = true;
                vp.Locked = true;

                res.ScaleLabel = chosenScaleLabel;
                res.CustomScale = chosenScale;
                res.ViewportCenter = new[] { Math.Round(safeCenterX, 3), Math.Round(safeCenterY, 3) };
                res.ViewportSize = new[] { Math.Round(vpW, 3), Math.Round(vpH, 3) };

                // 7. Update Sheet Title & Sheet Number (MTEXT on G-ANNO-TTLB + attributed blocks inside title block bounds)
                UpdateTitleBlockTextAndAttributes(tr, psBtr, tbExtents, req, res);

                // 8. Place & populate Section Title Bars (Anno-Title-R)
                double vpLeft = safeCenterX - (vpW * 0.5);
                double vpBottom = safeCenterY - (vpH * 0.5);
                PlaceAndPopulateTitleBars(db, tr, bt, psBtr, titleBarBlock, tbExtents, vpLeft, vpBottom, safeMaxX, notesReserve, detailNo, planTitle, chosenScaleLabel, req.PlaceNotesTitleBar, res);

                tr.Commit();

                // 9. Rename Layout tab outside primary entity edits (via LayoutManager)
                res.LayoutName = oldLayoutName;
                if (!string.IsNullOrWhiteSpace(req.SheetNumber) &&
                    !string.Equals(oldLayoutName, req.SheetNumber.Trim(), StringComparison.OrdinalIgnoreCase))
                {
                    try
                    {
                        var lm = LayoutManager.Current;
                        if (lm.GetLayoutId(req.SheetNumber.Trim()).IsNull)
                        {
                            lm.RenameLayout(oldLayoutName, req.SheetNumber.Trim());
                            res.LayoutName = req.SheetNumber.Trim();
                        }
                    }
                    catch (System.Exception layErr)
                    {
                        res.Warnings.Add($"Could not rename layout tab: {layErr.Message}");
                    }
                }
            }
        }

        private static void EnsureLayer(Database db, Transaction tr, string name, short colorIndex, bool isPlottable)
        {
            var lt = (LayerTable)tr.GetObject(db.LayerTableId, OpenMode.ForRead);
            if (!lt.Has(name))
            {
                lt.UpgradeOpen();
                var ltr = new LayerTableRecord
                {
                    Name = name,
                    Color = Color.FromColorIndex(ColorMethod.ByAci, colorIndex),
                    IsPlottable = isPlottable
                };
                lt.Add(ltr);
                tr.AddNewlyCreatedDBObject(ltr, true);
            }
            else
            {
                var ltr = (LayerTableRecord)tr.GetObject(lt[name], OpenMode.ForWrite);
                ltr.IsFrozen = false;
                ltr.IsOff = false;
                ltr.IsLocked = false;
            }
        }

        private static Extents3d ResolveAndNormalizeTitleBlock(
            Database db,
            Transaction tr,
            BlockTable bt,
            BlockTableRecord psBtr,
            SheetSetupRequest req,
            SheetSetupResult res)
        {
            BlockReference tbRef = null;
            BlockTableRecord tbDef = null;

            foreach (ObjectId id in psBtr)
            {
                if (tr.GetObject(id, OpenMode.ForRead) is BlockReference br)
                {
                    var btr = (BlockTableRecord)tr.GetObject(br.BlockTableRecord, OpenMode.ForRead);
                    string bname = btr.Name ?? "";
                    if (btr.IsFromExternalReference && IsTitleBlockName(bname))
                    {
                        tbRef = br;
                        tbDef = btr;
                        break;
                    }
                }
            }

            if (tbDef != null && !string.IsNullOrWhiteSpace(req.TitleBlockXrefPath))
            {
                string desiredPath = req.TitleBlockXrefPath.Trim();
                string absTb = ResolveRelativeToDwg(db.Filename, req.TargetDwg, desiredPath);
                if (!string.IsNullOrEmpty(absTb) && File.Exists(absTb))
                {
                    try
                    {
                        tbDef.UpgradeOpen();
                        tbDef.PathName = desiredPath;
                        var reloadIds = new ObjectIdCollection { tbDef.ObjectId };
                        db.ReloadXrefs(reloadIds);
                    }
                    catch (System.Exception ex)
                    {
                        res.Warnings.Add($"Title block Xref reload warning ({desiredPath}): {ex.Message}");
                    }
                }
            }
            else if (tbRef == null && !string.IsNullOrWhiteSpace(req.TitleBlockXrefPath))
            {
                string desiredPath = req.TitleBlockXrefPath.Trim();
                string absTb = ResolveRelativeToDwg(db.Filename, req.TargetDwg, desiredPath);
                if (!string.IsNullOrEmpty(absTb) && File.Exists(absTb))
                {
                    ObjectId tbId = AttachOrReuseXref(db, tr, bt, desiredPath, "x-TB", overlay: false);
                    if (!tbId.IsNull)
                    {
                        tbRef = new BlockReference(Point3d.Origin, tbId) { Layer = "0" };
                        psBtr.AppendEntity(tbRef);
                        tr.AddNewlyCreatedDBObject(tbRef, true);
                    }
                }
            }

            if (tbRef != null)
            {
                try
                {
                    Extents3d ext = tbRef.GeometricExtents;
                    double w = ext.MaxPoint.X - ext.MinPoint.X;
                    double h = ext.MaxPoint.Y - ext.MinPoint.Y;
                    // Guard against degenerate or wildly oversized uncleaned Xref extents
                    if (w >= 17.0 && w <= 60.0 && h >= 11.0 && h <= 45.0)
                        return ext;
                }
                catch (System.Exception)
                {
                    // Fall through to default paper bounds
                }
            }

            double defW = req.DefaultSheetWidth >= 17.0 ? req.DefaultSheetWidth : 42.0;
            double defH = req.DefaultSheetHeight >= 11.0 ? req.DefaultSheetHeight : 30.0;
            return new Extents3d(new Point3d(0, 0, 0), new Point3d(defW, defH, 0));
        }

        private static bool IsTitleBlockName(string name)
        {
            if (string.IsNullOrWhiteSpace(name)) return false;
            string up = name.ToUpperInvariant();
            return up == "X-TB" || up == "X_TB" || up.Contains("TITLE") || up.Contains("TITLBLK") || up.Contains("BORDER") || up.EndsWith("-TB") || up.EndsWith("_TB");
        }

        private static ObjectId AttachOrReuseXref(Database db, Transaction tr, BlockTable bt, string path, string blockName, bool overlay)
        {
            if (bt.Has(blockName))
            {
                var existing = (BlockTableRecord)tr.GetObject(bt[blockName], OpenMode.ForRead);
                if (existing.IsFromExternalReference)
                {
                    existing.UpgradeOpen();
                    existing.PathName = path;
                    return existing.ObjectId;
                }
                blockName = blockName + "_XREF";
            }

            return overlay ? db.OverlayXref(path, blockName) : db.AttachXref(path, blockName);
        }

        private static BlockReference FindBlockRefInSpace(Transaction tr, BlockTableRecord space, ObjectId btrId)
        {
            foreach (ObjectId id in space)
            {
                if (tr.GetObject(id, OpenMode.ForRead) is BlockReference br && br.BlockTableRecord == btrId)
                    return br;
            }
            return null;
        }

        private static bool TryComputeXrefFootprint(
            Database hostDb,
            Transaction tr,
            List<ObjectId> refIds,
            List<string> xrefFiles,
            out Extents3d resultExtents,
            out bool isFeetUnits)
        {
            resultExtents = new Extents3d();
            isFeetUnits = false;

            var xs = new List<double>();
            var ys = new List<double>();
            double rawMinX = double.MaxValue, rawMinY = double.MaxValue;
            double rawMaxX = double.MinValue, rawMaxY = double.MinValue;
            int entityCount = 0;

            // Prefer reading the clean Xref DWG directly in a side database for exact outlier-filtered Model Space geometry
            foreach (string file in xrefFiles)
            {
                try
                {
                    using (var sideDb = new Database(false, true))
                    {
                        sideDb.ReadDwgFile(file, FileOpenMode.OpenForReadAndAllShare, true, "");
                        if (sideDb.Insunits == UnitsValue.Feet)
                            isFeetUnits = true;

                        using (var sideTr = sideDb.TransactionManager.StartTransaction())
                        {
                            var sideBt = (BlockTable)sideTr.GetObject(sideDb.BlockTableId, OpenMode.ForRead);
                            var sideMs = (BlockTableRecord)sideTr.GetObject(sideBt[BlockTableRecord.ModelSpace], OpenMode.ForRead);
                            foreach (ObjectId eid in sideMs)
                            {
                                if (sideTr.GetObject(eid, OpenMode.ForRead) is Entity ent)
                                {
                                    try
                                    {
                                        Extents3d e = ent.GeometricExtents;
                                        if (IsValidExtents(e))
                                        {
                                            xs.Add(e.MinPoint.X);
                                            xs.Add(e.MaxPoint.X);
                                            ys.Add(e.MinPoint.Y);
                                            ys.Add(e.MaxPoint.Y);
                                            rawMinX = Math.Min(rawMinX, e.MinPoint.X);
                                            rawMinY = Math.Min(rawMinY, e.MinPoint.Y);
                                            rawMaxX = Math.Max(rawMaxX, e.MaxPoint.X);
                                            rawMaxY = Math.Max(rawMaxY, e.MaxPoint.Y);
                                            entityCount++;
                                        }
                                    }
                                    catch (System.Exception) { }
                                }
                            }
                            sideTr.Commit();
                        }
                    }
                }
                catch (System.Exception) { }
            }

            if (entityCount > 0)
            {
                if (xs.Count >= 20)
                {
                    xs.Sort();
                    ys.Sort();
                    // Trim extreme 2% outliers only when there are many entities so stray ticks don't wreck scale
                    int lo = Math.Max(0, (int)(xs.Count * 0.02));
                    int hi = Math.Min(xs.Count - 1, (int)(xs.Count * 0.98));
                    double trimMinX = xs[lo], trimMaxX = xs[hi];
                    double trimMinY = ys[lo], trimMaxY = ys[hi];
                    if (trimMaxX > trimMinX && trimMaxY > trimMinY)
                    {
                        resultExtents = new Extents3d(new Point3d(trimMinX, trimMinY, 0), new Point3d(trimMaxX, trimMaxY, 0));
                        return true;
                    }
                }
                resultExtents = new Extents3d(new Point3d(rawMinX, rawMinY, 0), new Point3d(rawMaxX, rawMaxY, 0));
                return true;
            }

            // Fallback: use GeometricExtents of attached BlockReference(s)
            bool any = false;
            Extents3d merged = new Extents3d();
            foreach (var rid in refIds)
            {
                if (tr.GetObject(rid, OpenMode.ForRead) is BlockReference br)
                {
                    try
                    {
                        Extents3d ext = br.GeometricExtents;
                        if (IsValidExtents(ext))
                        {
                            if (!any) { merged = ext; any = true; }
                            else merged.AddExtents(ext);
                        }
                    }
                    catch (System.Exception) { }
                }
            }

            if (any)
            {
                resultExtents = merged;
                return true;
            }
            return false;
        }

        private static bool IsValidExtents(Extents3d ext)
        {
            double w = ext.MaxPoint.X - ext.MinPoint.X;
            double h = ext.MaxPoint.Y - ext.MinPoint.Y;
            return !double.IsNaN(w) && !double.IsInfinity(w) && w >= 0 && h >= 0 && w < 1e7 && h < 1e7;
        }

        private static Viewport FindOrCreateModelViewport(Transaction tr, BlockTableRecord psBtr, string vpLayer)
        {
            foreach (ObjectId id in psBtr)
            {
                if (tr.GetObject(id, OpenMode.ForRead) is Viewport existing && existing.Number > 1)
                {
                    existing.UpgradeOpen();
                    existing.Layer = vpLayer;
                    return existing;
                }
            }

            var vp = new Viewport { Layer = vpLayer };
            psBtr.AppendEntity(vp);
            tr.AddNewlyCreatedDBObject(vp, true);
            return vp;
        }

        private static void UpdateTitleBlockTextAndAttributes(
            Transaction tr,
            BlockTableRecord psBtr,
            Extents3d tbExtents,
            SheetSetupRequest req,
            SheetSetupResult res)
        {
            double minX = tbExtents.MinPoint.X - 0.5;
            double minY = tbExtents.MinPoint.Y - 0.5;
            double maxX = tbExtents.MaxPoint.X + 0.5;
            double maxY = tbExtents.MaxPoint.Y + 0.5;

            foreach (ObjectId id in psBtr)
            {
                var obj = tr.GetObject(id, OpenMode.ForRead);

                if (obj is MText mt)
                {
                    if (!IsPointInside(mt.Location, minX, minY, maxX, maxY)) continue;
                    string plain = StripMTextFormatting(mt.Text ?? mt.Contents ?? "").Trim();
                    if (string.IsNullOrEmpty(plain)) continue;

                    bool onTitleLayer = string.Equals(mt.Layer, "G-ANNO-TTLB", StringComparison.OrdinalIgnoreCase)
                        || mt.Location.X >= (tbExtents.MinPoint.X + (tbExtents.MaxPoint.X - tbExtents.MinPoint.X) * 0.72);
                    if (!onTitleLayer) continue;

                    if (!string.IsNullOrWhiteSpace(req.SheetNumber) && SheetCodeRegex.IsMatch(plain))
                    {
                        mt.UpgradeOpen();
                        mt.Contents = PreserveMTextFormatting(mt.Contents, req.SheetNumber.Trim());
                        res.UpdatedTitleFields.Add($"MTEXT SheetNo -> {req.SheetNumber.Trim()}");
                    }
                    else if (!string.IsNullOrWhiteSpace(req.SheetTitle) && LooksLikeSheetTitle(plain))
                    {
                        mt.UpgradeOpen();
                        mt.Contents = PreserveMTextFormatting(mt.Contents, req.SheetTitle.Trim());
                        res.UpdatedTitleFields.Add($"MTEXT SheetTitle -> {req.SheetTitle.Trim()}");
                    }
                }
                else if (obj is DBText dt)
                {
                    if (!IsPointInside(dt.Position, minX, minY, maxX, maxY)) continue;
                    string plain = (dt.TextString ?? "").Trim();
                    if (string.IsNullOrEmpty(plain)) continue;

                    bool onTitleLayer = string.Equals(dt.Layer, "G-ANNO-TTLB", StringComparison.OrdinalIgnoreCase)
                        || dt.Position.X >= (tbExtents.MinPoint.X + (tbExtents.MaxPoint.X - tbExtents.MinPoint.X) * 0.72);
                    if (!onTitleLayer) continue;

                    if (!string.IsNullOrWhiteSpace(req.SheetNumber) && SheetCodeRegex.IsMatch(plain))
                    {
                        dt.UpgradeOpen();
                        dt.TextString = req.SheetNumber.Trim();
                        res.UpdatedTitleFields.Add($"TEXT SheetNo -> {req.SheetNumber.Trim()}");
                    }
                    else if (!string.IsNullOrWhiteSpace(req.SheetTitle) && LooksLikeSheetTitle(plain))
                    {
                        dt.UpgradeOpen();
                        dt.TextString = req.SheetTitle.Trim();
                        res.UpdatedTitleFields.Add($"TEXT SheetTitle -> {req.SheetTitle.Trim()}");
                    }
                }
                else if (obj is BlockReference br && br.AttributeCollection != null && br.AttributeCollection.Count > 0)
                {
                    if (!IsPointInside(br.Position, minX, minY, maxX, maxY)) continue;
                    string bname = GetEffectiveBlockName(tr, br);
                    if (!IsTitleBlockName(bname)) continue;

                    foreach (ObjectId attId in br.AttributeCollection)
                    {
                        if (tr.GetObject(attId, OpenMode.ForRead) is AttributeReference att)
                        {
                            string tag = (att.Tag ?? "").Trim();
                            if (!string.IsNullOrWhiteSpace(req.SheetNumber) && SheetNoAttrTags.Contains(tag))
                            {
                                att.UpgradeOpen();
                                att.TextString = req.SheetNumber.Trim();
                                res.UpdatedTitleFields.Add($"ATTR {tag} -> {req.SheetNumber.Trim()}");
                            }
                            else if (!string.IsNullOrWhiteSpace(req.SheetTitle) && SheetTitleAttrTags.Contains(tag))
                            {
                                att.UpgradeOpen();
                                att.TextString = req.SheetTitle.Trim();
                                res.UpdatedTitleFields.Add($"ATTR {tag} -> {req.SheetTitle.Trim()}");
                            }
                            else if (!string.IsNullOrWhiteSpace(req.ProjectNumber) && ProjectNoAttrTags.Contains(tag))
                            {
                                att.UpgradeOpen();
                                att.TextString = req.ProjectNumber.Trim();
                                res.UpdatedTitleFields.Add($"ATTR {tag} -> {req.ProjectNumber.Trim()}");
                            }
                            else if (!string.IsNullOrWhiteSpace(req.ProjectName) && ProjectNameAttrTags.Contains(tag))
                            {
                                att.UpgradeOpen();
                                att.TextString = req.ProjectName.Trim();
                                res.UpdatedTitleFields.Add($"ATTR {tag} -> {req.ProjectName.Trim()}");
                            }
                        }
                    }
                }
            }
        }

        private static void PlaceAndPopulateTitleBars(
            Database db,
            Transaction tr,
            BlockTable bt,
            BlockTableRecord psBtr,
            string titleBarBlock,
            Extents3d tbExtents,
            double vpLeft,
            double vpBottom,
            double safeMaxX,
            double notesReserve,
            string detailNo,
            string planTitle,
            string scaleLabel,
            bool placeNotesTitleBar,
            SheetSetupResult res)
        {
            var existingBars = new List<BlockReference>();
            foreach (ObjectId id in psBtr)
            {
                if (tr.GetObject(id, OpenMode.ForRead) is BlockReference br)
                {
                    string effName = GetEffectiveBlockName(tr, br);
                    if (string.Equals(effName, titleBarBlock, StringComparison.OrdinalIgnoreCase))
                        existingBars.Add(br);
                }
            }

            BlockReference planBar = null;
            BlockReference notesBar = null;
            foreach (var bar in existingBars)
            {
                string titleVal = ReadAttr(tr, bar, "DETAILTITLE");
                if (string.Equals(titleVal, "NOTES", StringComparison.OrdinalIgnoreCase) && notesBar == null)
                    notesBar = bar;
                else if (planBar == null)
                    planBar = bar;
            }

            double barY = Math.Max(tbExtents.MinPoint.Y + 0.65, vpBottom - 0.55);
            Point3d planBarPt = new Point3d(vpLeft + 0.45, barY, 0.0);

            if (planBar != null)
            {
                planBar.UpgradeOpen();
                MoveBlockRef(tr, planBar, planBarPt);
                SetTitleBarAttrs(tr, planBar, detailNo, planTitle, "SCALE", scaleLabel);
                res.PlacedTitleBars.Add($"{titleBarBlock} [{detailNo}: {planTitle} @ {scaleLabel}]");
            }
            else if (bt.Has(titleBarBlock))
            {
                var def = (BlockTableRecord)tr.GetObject(bt[titleBarBlock], OpenMode.ForRead);
                var inserted = InsertAttributedBlock(tr, psBtr, def, planBarPt, "0");
                SetTitleBarAttrs(tr, inserted, detailNo, planTitle, "SCALE", scaleLabel);
                res.PlacedTitleBars.Add($"{titleBarBlock} (inserted) [{detailNo}: {planTitle} @ {scaleLabel}]");
            }
            else
            {
                res.Warnings.Add($"Section title bar block '{titleBarBlock}' was not found in drawing block table.");
            }

            if (placeNotesTitleBar && notesBar != null && notesReserve >= 2.5)
            {
                Point3d notesPt = new Point3d(safeMaxX + 0.45, barY, 0.0);
                notesBar.UpgradeOpen();
                MoveBlockRef(tr, notesBar, notesPt);
                SetTitleBarAttrs(tr, notesBar, "2", "NOTES", "SCALE", "NTS");
                res.PlacedTitleBars.Add($"{titleBarBlock} [2: NOTES @ NTS]");
            }
        }

        private static BlockReference InsertAttributedBlock(Transaction tr, BlockTableRecord space, BlockTableRecord def, Point3d position, string layer)
        {
            var br = new BlockReference(position, def.ObjectId) { Layer = layer };
            space.AppendEntity(br);
            tr.AddNewlyCreatedDBObject(br, true);
            foreach (ObjectId entId in def)
            {
                if (tr.GetObject(entId, OpenMode.ForRead) is AttributeDefinition ad && !ad.Constant)
                {
                    var ar = new AttributeReference();
                    ar.SetAttributeFromBlock(ad, br.BlockTransform);
                    ar.TextString = ad.TextString;
                    br.AttributeCollection.AppendAttribute(ar);
                    tr.AddNewlyCreatedDBObject(ar, true);
                }
            }
            return br;
        }

        private static void MoveBlockRef(Transaction tr, BlockReference br, Point3d target)
        {
            Vector3d delta = target - br.Position;
            if (delta.Length > 1e-6)
                br.TransformBy(Matrix3d.Displacement(delta));
        }

        private static string ReadAttr(Transaction tr, BlockReference br, string tag)
        {
            foreach (ObjectId attId in br.AttributeCollection)
            {
                if (tr.GetObject(attId, OpenMode.ForRead) is AttributeReference ar &&
                    string.Equals(ar.Tag, tag, StringComparison.OrdinalIgnoreCase))
                    return (ar.TextString ?? "").Trim();
            }
            return "";
        }

        private static void SetTitleBarAttrs(Transaction tr, BlockReference br, string no, string title, string scale1, string scale2)
        {
            foreach (ObjectId attId in br.AttributeCollection)
            {
                if (tr.GetObject(attId, OpenMode.ForRead) is AttributeReference ar)
                {
                    string tag = (ar.Tag ?? "").Trim().ToUpperInvariant();
                    if (tag == "NO") { ar.UpgradeOpen(); ar.TextString = no; }
                    else if (tag == "DETAILTITLE") { ar.UpgradeOpen(); ar.TextString = title; }
                    else if (tag == "SCALE1") { ar.UpgradeOpen(); ar.TextString = scale1; }
                    else if (tag == "SCALE2") { ar.UpgradeOpen(); ar.TextString = scale2; }
                }
            }
        }

        private static string GetEffectiveBlockName(Transaction tr, BlockReference br)
        {
            ObjectId defId = br.IsDynamicBlock ? br.DynamicBlockTableRecord : br.BlockTableRecord;
            if (defId.IsNull) return "";
            var btr = (BlockTableRecord)tr.GetObject(defId, OpenMode.ForRead);
            return btr.Name ?? "";
        }

        private static bool IsPointInside(Point3d pt, double minX, double minY, double maxX, double maxY)
            => pt.X >= minX && pt.X <= maxX && pt.Y >= minY && pt.Y <= maxY;

        private static bool LooksLikeSheetTitle(string plain)
        {
            string up = plain.ToUpperInvariant();
            if (up.Length > 64) return false;
            return SheetTitleKeywords.Any(k => up.Contains(k));
        }

        private static string StripMTextFormatting(string raw)
        {
            if (string.IsNullOrEmpty(raw)) return "";
            string s = Regex.Replace(raw, @"\\P", " ");
            s = Regex.Replace(s, @"\\[A-Za-z][^;]*;", "");
            s = s.Replace("{", "").Replace("}", "");
            return s.Trim();
        }

        private static string PreserveMTextFormatting(string existingContents, string newText)
        {
            if (string.IsNullOrEmpty(existingContents)) return newText;
            var m = MTextFormatWrapperRegex.Match(existingContents.Trim());
            if (m.Success)
                return m.Groups[1].Value + newText + m.Groups[3].Value;
            return newText;
        }

        private static string SanitizeBlockName(string raw)
        {
            if (string.IsNullOrWhiteSpace(raw)) return "XREF_BG";
            string cleaned = Regex.Replace(raw.Trim(), @"[<>\/\\"":;\?\*\|=`,]", "_");
            return string.IsNullOrWhiteSpace(cleaned) ? "XREF_BG" : cleaned;
        }

        private static string ResolveRelativeToDwg(string dbFile, string reqTarget, string relPath)
        {
            if (Path.IsPathRooted(relPath)) return relPath;
            string anchor = !string.IsNullOrWhiteSpace(reqTarget) ? reqTarget : dbFile;
            string dir = string.IsNullOrWhiteSpace(anchor) ? "" : Path.GetDirectoryName(anchor);
            if (string.IsNullOrWhiteSpace(dir)) return relPath;
            return Path.GetFullPath(Path.Combine(dir, relPath));
        }

        private static T ReadJson<T>(string path)
        {
            using (var fs = File.OpenRead(path))
            {
                var ser = new DataContractJsonSerializer(typeof(T));
                return (T)ser.ReadObject(fs);
            }
        }

        private static void WriteJson<T>(string path, T obj)
        {
            var dir = Path.GetDirectoryName(path);
            if (!string.IsNullOrWhiteSpace(dir)) Directory.CreateDirectory(dir);
            using (var ms = new MemoryStream())
            {
                var ser = new DataContractJsonSerializer(typeof(T));
                ser.WriteObject(ms, obj);
                File.WriteAllText(path, Encoding.UTF8.GetString(ms.ToArray()), new UTF8Encoding(false));
            }
        }
    }
}
