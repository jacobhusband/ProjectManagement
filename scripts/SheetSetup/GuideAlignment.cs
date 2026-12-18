using System;
using System.Collections.Generic;
using System.IO;
using System.Linq;
using System.Runtime.Serialization;
using Autodesk.AutoCAD.ApplicationServices.Core;
using Autodesk.AutoCAD.DatabaseServices;
using Autodesk.AutoCAD.Geometry;
using Autodesk.AutoCAD.Runtime;

namespace Acies.SheetSetup
{
    public partial class Commands
    {
        [DataContract]
        private class GridResult
        {
            [DataMember] public double[] bounds;
            [DataMember] public double[] notes;
            [DataMember] public double[] plan;
            [DataMember] public double[] lettering;
            [DataMember] public double templateScale;
            [DataMember] public string error;
        }

        // Runs on the just-configured scratch sheet, after ACIESCLEANJOB. The
        // original output remains available until the second save succeeds.
        [CommandMethod("ACIESALIGNGUIDES")]
        public static void AlignGuides()
        {
            string result = Environment.GetEnvironmentVariable("ACIES_GRID_RESULT");
            if (string.IsNullOrEmpty(result)) return;
            var report = new GridResult();
            try
            {
                var db = Application.DocumentManager.MdiActiveDocument.Database;
                using (var tr = db.TransactionManager.StartTransaction())
                {
                    var layouts = (DBDictionary)tr.GetObject(db.LayoutDictionaryId, OpenMode.ForRead);
                    string name = Environment.GetEnvironmentVariable("ACIES_GRID_LAYOUT");
                    if (!layouts.Contains(name)) return;
                    var layout = (Layout)tr.GetObject(layouts.GetAt(name), OpenMode.ForRead);
                    if (layout.ModelType) return;
                    var paper = (BlockTableRecord)tr.GetObject(layout.BlockTableRecordId, OpenMode.ForRead);
                    var entities = paper.Cast<ObjectId>().Select(id => tr.GetObject(id, OpenMode.ForRead)).OfType<Entity>().ToList();
                    var borders = entities.OfType<BlockReference>().Where(b => b.Name.Equals("x-TB", StringComparison.OrdinalIgnoreCase)).ToList();
                    if (borders.Count != 1) return;
                    var grid = ReadGuideGrid(tr, borders[0]);
                    if (grid == null) return;
                    string borderPath = Environment.GetEnvironmentVariable("ACIES_GRID_BORDER");
                    if (!string.IsNullOrEmpty(borderPath))
                        AlignLettering(tr, entities, borders[0], grid, borderPath, report);
                    if (Environment.GetEnvironmentVariable("ACIES_GRID_PLAN") == "1" &&
                        AlignPlan(tr, entities, grid, report) && report.lettering != null)
                        ParkSpareHvacRow(tr, entities, grid);
                    if (report.bounds == null && report.lettering == null) return;
                    tr.Commit();
                }
                db.SaveAs(Path.ChangeExtension(result, "dwg"), DwgVersion.Current);
            }
            catch (System.Exception ex) { report.error = ex.Message; }
            finally { WriteJson(result, report); }
        }

        private static TitleblockGrid ReadGuideGrid(Transaction tr, BlockReference border)
        {
            var layers = new Dictionary<ObjectId, TitleblockGrid>();
            int budget = 30000;
            void Walk(BlockTableRecord block, Matrix3d matrix, int depth)
            {
                foreach (ObjectId id in block)
                {
                    if (--budget < 0) return;
                    var entity = tr.GetObject(id, OpenMode.ForRead) as Entity;
                    if (entity == null || !entity.Visible) continue;
                    if (entity is BlockReference nested && depth < 6)
                    {
                        var child = (BlockTableRecord)tr.GetObject(nested.BlockTableRecord, OpenMode.ForRead);
                        if (!child.IsFromExternalReference)
                            Walk(child, matrix * nested.BlockTransform, depth + 1);
                        continue;
                    }
                    if (!(entity is Line || entity is Polyline)) continue;
                    var layer = (LayerTableRecord)tr.GetObject(entity.LayerId, OpenMode.ForRead);
                    // Bound consultant layers such as XTTBL$0$NonPlot can have
                    // IsPlottable set. Require the exact name and full geometry.
                    string name = layer.Name;
                    if (!name.EndsWith("$0$NonPlot", StringComparison.OrdinalIgnoreCase) &&
                        !(name.EndsWith("|NonPlot", StringComparison.OrdinalIgnoreCase) && !layer.IsPlottable)) continue;
                    if (!layers.TryGetValue(entity.LayerId, out var grid))
                        layers[entity.LayerId] = grid = new TitleblockGrid();
                    void Add(Point3d start, Point3d end)
                    {
                        var a = start.TransformBy(matrix);
                        var b = end.TransformBy(matrix);
                        grid.Add(a.X, a.Y, b.X, b.Y);
                    }
                    if (entity is Line line) Add(line.StartPoint, line.EndPoint);
                    else if (entity is Polyline poly)
                    {
                        int n = poly.NumberOfVertices;
                        for (int i = 0; i < (poly.Closed ? n : n-1); ++i)
                        {
                            if (--budget < 0) return;
                            if (poly.GetBulgeAt(i) == 0) Add(poly.GetPoint3dAt(i), poly.GetPoint3dAt((i+1)%n));
                        }
                    }
                }
            }
            var source = (BlockTableRecord)tr.GetObject(border.BlockTableRecord, OpenMode.ForRead);
            if (!source.IsFromExternalReference || source.XrefStatus != XrefStatus.Resolved) return null;
            Walk(source, border.BlockTransform, 0);
            var matches = layers.Values.Where(g => g.TryMatch()).ToList();
            return budget >= 0 && matches.Count == 1 ? matches[0] : null;
        }

        private static bool AlignPlan(Transaction tr, List<Entity> entities, TitleblockGrid grid, GridResult report)
        {
            var blocks = entities.OfType<BlockReference>().ToList();

            var views = entities.OfType<Viewport>().Where(v => v.Layer.Equals("E-VPORT", StringComparison.OrdinalIgnoreCase)).ToList();
            var lines = entities.OfType<Line>().Where(l => l.Layer.Equals("XTITLE", StringComparison.OrdinalIgnoreCase)).ToList();
            // Some templates retain spare annotations with identical attribute
            // values. The generated pair is anchored to the lower rule ends.
            var bars = blocks.Where(b => GetEffectiveBlockName(tr, b).Equals("Anno-Title-R", StringComparison.OrdinalIgnoreCase)
                && lines.Any(l => l.EndPoint.DistanceTo(b.Position) < .001 && l.Delta.X > 4)).ToList();
            if (views.Count != 1 || bars.Count != 2) return false;
            var notes = bars.FirstOrDefault(b => ReadAttr(tr, b, "DETAILTITLE").Equals("NOTES", StringComparison.OrdinalIgnoreCase));
            if (notes == null) return false;
            var plan = bars.First(b => b != notes);
            var vp = views[0];
            if (vp.NonRectClipOn || vp.Width > grid.Right-grid.Left+.001) return false;

            // Recognize the generated stacked or side-by-side rows by their
            // endpoints. Never stretch unrelated template linework on XTITLE.
            bool stacked = Math.Abs(plan.Position.X-notes.Position.X) < .001;
            double divider = stacked ? grid.Right : grid.Right-(notes.Position.X-plan.Position.X);
            double maxX = divider - vp.Width/2 - (stacked ? 0 : .1);
            double minX = grid.Left + vp.Width/2;
            double minY = grid.Bottom + (stacked ? 1.45 : .75) + vp.Height/2;
            double maxY = grid.Top - vp.Height/2;
            if (minX > maxX+.001 || minY > maxY) return false;
            double centerX = Math.Max(minX, Math.Min(maxX, vp.CenterPoint.X));
            double centerY = Math.Max(minY, Math.Min(maxY, vp.CenterPoint.Y));
            double planY = stacked ? centerY-vp.Height/2-.7 : grid.Bottom;

            var rules = new Dictionary<Line, (Point3d start, Point3d end)>();
            bool Rule(Point3d oldEnd, bool vertical, double left, double bottom, double right, double top)
            {
                var found = lines.Where(l => (vertical ? l.StartPoint : l.EndPoint).DistanceTo(oldEnd) < .001 &&
                    (vertical ? Math.Abs(l.Delta.X) < .001 && l.Delta.Y > 10 :
                                Math.Abs(l.Delta.Y) < .001 && l.Delta.X > 4)).ToList();
                if (found.Count != 1 || rules.ContainsKey(found[0])) return false;
                rules.Add(found[0], (new Point3d(left,bottom,0), new Point3d(right,top,0)));
                return true;
            }
            foreach (double dy in new[] {0.0, .5})
            {
                var offset = new Vector3d(0, dy, 0);
                if (!Rule(plan.Position+offset, false, grid.Left, planY+dy, divider, planY+dy) ||
                    !Rule(notes.Position+offset, false, stacked ? grid.Left : divider, grid.Bottom+dy, grid.Right, grid.Bottom+dy))
                    return false;
            }
            if (!Rule(notes.Position, true, grid.Right, grid.Bottom, grid.Right, grid.Top) ||
                (!stacked && !Rule(plan.Position, true, divider, grid.Bottom, divider, grid.Top))) return false;

            foreach (var rule in rules)
            {
                rule.Key.UpgradeOpen();
                rule.Key.StartPoint = rule.Value.start;
                rule.Key.EndPoint = rule.Value.end;
            }
            notes.UpgradeOpen();
            plan.UpgradeOpen();
            MoveBlockRef(tr, notes, new Point3d(grid.Right, grid.Bottom, 0));
            MoveBlockRef(tr, plan, new Point3d(divider, planY, 0));
            vp.UpgradeOpen();
            vp.CenterPoint = new Point3d(centerX, centerY, vp.CenterPoint.Z);
            report.bounds = new[] {grid.Left, grid.Bottom, grid.Right, grid.Top};
            report.notes = new[] {notes.Position.X, notes.Position.Y};
            report.plan = new[] {plan.Position.X, plan.Position.Y};
            return true;
        }
    }
}
