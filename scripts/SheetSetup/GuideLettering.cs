using System;
using System.Collections.Generic;
using System.IO;
using System.Linq;
using Autodesk.AutoCAD.DatabaseServices;
using Autodesk.AutoCAD.Geometry;

namespace Acies.SheetSetup
{
    public partial class Commands
    {
        private static (AttributeReference number, AttributeReference title) FindSheetAttributes(
            Transaction tr, BlockTableRecord space, TitleblockGrid grid)
        {
            // VA supplies both a sample outside the sheet and the actual insert.
            // The on-sheet insert sits at the lower right corner of the frame.
            var inserts = space.Cast<ObjectId>().Select(id => tr.GetObject(id, OpenMode.ForRead))
                .OfType<BlockReference>().Where(b => b.Name.Split('|').Last().Equals("VA-TTBL", StringComparison.OrdinalIgnoreCase)
                    && Math.Abs(b.Position.X-grid.FrameRight) < .02 && Math.Abs(b.Position.Y) < .02
                    && Math.Abs(b.Rotation) < .001 && Math.Abs(b.ScaleFactors.X-1) < .001
                    && Math.Abs(b.ScaleFactors.Y-1) < .001).ToList();
            if (inserts.Count != 1) return default;
            var attrs = inserts[0].AttributeCollection.Cast<ObjectId>()
                .Select(id => (AttributeReference)tr.GetObject(id, OpenMode.ForRead)).ToList();
            var numbers = attrs.Where(a => a.Tag.Equals("Sheetnumber", StringComparison.OrdinalIgnoreCase)).ToList();
            var titles = attrs.Where(a => a.Tag.Equals("Sheettitle", StringComparison.OrdinalIgnoreCase)).ToList();
            if (numbers.Count != 1 || titles.Count != 1 || !titles[0].IsMTextAttribute ||
                numbers[0].HorizontalMode != TextHorizontalMode.TextRight) return default;
            return (numbers[0],titles[0]);
        }

        private static void AlignLettering(Transaction tr, List<Entity> entities, BlockReference border,
            TitleblockGrid grid, string target, GridResult report)
        {
            if (border.Position.DistanceTo(Point3d.Origin) > .001 || Math.Abs(border.Rotation) > .001 ||
                Math.Abs(border.ScaleFactors.X-1) > .001 || Math.Abs(border.ScaleFactors.Y-1) > .001) return;
            var source = (BlockTableRecord)tr.GetObject(border.BlockTableRecord, OpenMode.ForRead);
            var fields = FindSheetAttributes(tr, source, grid);
            if (fields.title == null) return;
            var baseline = fields.number.AlignmentPoint;
            Point3d anchor;
            using (var text = fields.title.MTextAttribute)
            {
                if (text.Attachment != AttachmentPoint.MiddleRight) return;
                anchor = text.Location;
            }
            if (Math.Abs(anchor.X-baseline.X) > .02 || anchor.X-grid.Right < 3.4 ||
                anchor.X >= grid.FrameRight || baseline.Y < .6 || baseline.Y > 1.1 ||
                anchor.Y < 4.9 || anchor.Y > 5.3) return;

            var titles = entities.OfType<MText>().Where(t => t.Layer.Equals("E-TTLB-TITLE", StringComparison.OrdinalIgnoreCase)).ToList();
            var numbers = entities.OfType<MText>().Where(t => t.Layer.Equals("E-TTLB-NO", StringComparison.OrdinalIgnoreCase)).ToList();
            if (titles.Count != 1 || numbers.Count != 1) return;
            var title = titles[0];
            var number = numbers[0];
            // Keep the first 1.25 inches clear of the north symbol. Both
            // fields use the actual right justification, never the start of
            // the architect's old text (which depends on its string length).
            FitLabel(title, anchor, anchor.X-grid.Right-1.25, 1.18, fields.title.Height);
            var center = baseline + new Vector3d(0, fields.number.Height/2, 0);
            FitLabel(number, center, baseline.X-grid.Right-.24, 1.60, fields.number.Height, true);

            if (!File.Exists(target)) MakeElectricalBorder(target, grid);
            source.UpgradeOpen();
            source.PathName = @"..\Xrefs\" + Path.GetFileName(target);
            report.lettering = new[] {anchor.X, anchor.Y, center.Y, title.ActualWidth, title.ActualHeight,
                number.ActualWidth, number.ActualHeight};
            AlignScheduleBar(tr, entities, grid, report);
            FitTemplateContent(tr, entities, title.Text, grid, report);
        }

        // The standard templates place these unscaled examples on 30x42
        // paper. Restrict the fit to their on-page group, never plan views
        // or the detail library parked outside the paper.
        private static void FitTemplateContent(Transaction tr, List<Entity> entities, string title,
            TitleblockGrid grid, GridResult report)
        {
            var content = new List<Entity>();
            Viewport details = null;
            if (title == "ELECTRICAL SPECIFICATIONS")
            {
                content.AddRange(entities.OfType<MText>().Where(t => t.Layer == "EL-NOTES" &&
                    t.GeometricExtents.MinPoint.X > 0 && t.GeometricExtents.MinPoint.Y > 0));
                if (content.Count != 1) return;
            }
            else if (title == "ELECTRICAL LIGHTING DETAILS")
            {
                var views = entities.OfType<Viewport>().Where(v => v.Layer == "DEFPOINTS").ToList();
                if (views.Count != 1 || !views[0].NonRectClipOn) return;
                details = views[0];
                var clip = tr.GetObject(details.NonRectClipEntityId, OpenMode.ForRead) as Polyline;
                if (clip == null || clip.Layer != "DEFPOINTS") return;
                content.Add(clip);
                content.AddRange(entities.OfType<BlockReference>().Where(b => b.Layer == "E-LITE-SWCH" &&
                    b.Position.X > 9 && b.Position.X < 37 && b.Position.Y > 1 && b.Position.Y < 29));
            }
            else if (title == "ELECTRICAL GENERAL INFORMATION")
            {
                var layers = new HashSet<string>(StringComparer.OrdinalIgnoreCase)
                    { "E-NOTES", "XTITLE", "E-spec", "E-LITE-N", "0", "DEFPOINTS" };
                foreach (var e in entities.Where(e => !(e is Viewport) && layers.Contains(e.Layer)))
                {
                    if (!e.Bounds.HasValue) continue;
                    var box = e.GeometricExtents;
                    if (box.MinPoint.X >= 0 && box.MaxPoint.X <= 38.5 && box.MinPoint.Y > 0 &&
                        box.MaxPoint.Y < 30) content.Add(e);
                }
                if (content.OfType<Table>().Count() != 3) return;
            }
            else return;

            var bounds = content[0].GeometricExtents;
            foreach (var e in content.Skip(1)) bounds.AddExtents(e.GeometricExtents);
            double w = bounds.MaxPoint.X-bounds.MinPoint.X, h = bounds.MaxPoint.Y-bounds.MinPoint.Y;
            if (bounds.MaxPoint.X <= grid.Right || w < 25 || w > 33 || h < 20 || h > 30) return;
            double factor = Math.Min(1, Math.Min((grid.Right-grid.Left-.4)/w, (grid.Top-grid.Bottom-.4)/h));
            var center = bounds.MinPoint + (bounds.MaxPoint-bounds.MinPoint)*.5;
            var to = new Point3d((grid.Right+grid.Left)/2,(grid.Top+grid.Bottom)/2,0);
            var transform = Matrix3d.Displacement(to-center)*Matrix3d.Scaling(factor,center);
            double scale = details?.CustomScale ?? 0;
            bool locked = details?.Locked ?? false;
            var viewCenter = details?.ViewCenter ?? Point2d.Origin;
            if (details != null)
            {
                // A live clip moves the viewport when its polyline changes.
                // Detach while transforming so AutoCAD cannot pan it twice.
                details.UpgradeOpen();
                details.Locked = false;
                details.NonRectClipOn = false;
                details.NonRectClipEntityId = ObjectId.Null;
                details.TransformBy(transform);
            }
            foreach (var e in content)
            {
                e.UpgradeOpen();
                e.TransformBy(transform);
            }
            if (details != null)
            {
                details.NonRectClipEntityId = content[0].ObjectId;
                details.NonRectClipOn = true;
                details.CustomScale = scale*factor;
                details.ViewCenter = viewCenter;
                details.Locked = locked;
            }
            report.templateScale = factor;
        }

        private static void ParkSpareHvacRow(Transaction tr, List<Entity> entities, TitleblockGrid grid)
        {
            var spare = entities.OfType<BlockReference>().Where(b => b.Layer == "0" &&
                Math.Abs(b.Position.Y-.55) < .04 &&
                GetEffectiveBlockName(tr,b).Equals("Anno-Title-R", StringComparison.OrdinalIgnoreCase))
                .OrderBy(b => b.Position.X).ToList();
            if (spare.Count != 2 || spare[1].Position.X <= grid.FrameRight ||
                ReadAttr(tr,spare[0],"DETAILTITLE") != "NOTES" ||
                ReadAttr(tr,spare[1],"DETAILTITLE") != "ELECTRICAL HVAC PLAN") return;
            var group = new List<Entity>(spare);
            foreach (var b in spare)
            {
                var dividers = entities.OfType<Line>().Where(l => l.Layer == "E-NOTES" &&
                    l.StartPoint.DistanceTo(b.Position) < .01 && Math.Abs(l.Delta.X) < .001 &&
                    l.EndPoint.Y > grid.Top).ToList();
                if (dividers.Count != 1) return;
                group.Add(dividers[0]);
            }
            foreach (var dy in new[] {0.0, .5})
            {
                var end = spare[1].Position + new Vector3d(0,dy,0);
                var rules = entities.OfType<Polyline>().Where(p => p.Layer == "XTITLE" &&
                    !p.Closed && p.NumberOfVertices == 2 && p.GetBulgeAt(0) == 0 &&
                    p.EndPoint.DistanceTo(end) < .01 && p.StartPoint.X < grid.Left+1 &&
                    Math.Abs(p.StartPoint.Y-end.Y) < .01).ToList();
                if (rules.Count != 1) return;
                group.Add(rules[0]);
            }
            var park = Matrix3d.Displacement(new Vector3d(0, grid.Top+10, 0));
            foreach (var entity in group)
            {
                entity.UpgradeOpen();
                entity.TransformBy(park);
            }
        }

        private static void AlignScheduleBar(Transaction tr, List<Entity> entities, TitleblockGrid grid, GridResult report)
        {
            // The single-line template has both a generated bar and a spare
            // wider "PANEL SCHEDULES" bar spanning the same row. Only act on
            // the complete pair of blocks and their four matching rules.
            var row = entities.Where(e => e.Layer.Equals("XTITLE", StringComparison.OrdinalIgnoreCase)).ToList();
            var bars = row.OfType<BlockReference>().Where(b => Math.Abs(b.Position.Y-.55) < .04 &&
                GetEffectiveBlockName(tr,b).Equals("Anno-Title-R", StringComparison.OrdinalIgnoreCase)).ToList();
            if (bars.Count != 2) return;
            var spare = bars.FirstOrDefault(b => b.Position.X > grid.FrameRight &&
                ReadAttr(tr,b,"DETAILTITLE").IndexOf("PANEL SCHEDULE", StringComparison.OrdinalIgnoreCase) >= 0);
            if (spare == null) return;
            var active = bars.First(b => b != spare);
            if (active.Position.X <= grid.Right || active.Position.X >= grid.FrameRight ||
                ReadAttr(tr,active,"DETAILTITLE").IndexOf("SINGLE-LINE", StringComparison.OrdinalIgnoreCase) < 0) return;

            var rules = row.OfType<Line>().Where(l => l.Delta.X > 20 && Math.Abs(l.Delta.Y) < .001).ToList();
            var old = row.OfType<Polyline>().Where(p => !p.Closed && p.NumberOfVertices == 2 &&
                p.GetBulgeAt(0) == 0 && p.EndPoint.X-p.StartPoint.X > 20 &&
                Math.Abs(p.EndPoint.Y-p.StartPoint.Y) < .001).ToList();
            foreach (var dy in new[] {0.0, .5})
            {
                var offset = new Vector3d(0,dy,0);
                if (rules.Count(l => l.EndPoint.DistanceTo(active.Position+offset) < .001) != 1 ||
                    old.Count(p => p.EndPoint.DistanceTo(spare.Position+offset) < .001) != 1) return;
            }
            var park = Matrix3d.Displacement(new Vector3d(0,grid.Top+6,0));
            foreach (var dy in new[] {0.0, .5})
            {
                var offset = new Vector3d(0,dy,0);
                var line = rules.Single(l => l.EndPoint.DistanceTo(active.Position+offset) < .001);
                var sample = old.Single(p => p.EndPoint.DistanceTo(spare.Position+offset) < .001);
                sample.UpgradeOpen();
                sample.TransformBy(park);
                line.UpgradeOpen();
                line.StartPoint = new Point3d(grid.Left,grid.Bottom+dy,0);
                line.EndPoint = new Point3d(grid.Right,grid.Bottom+dy,0);
            }
            spare.UpgradeOpen();
            spare.TransformBy(park);
            active.UpgradeOpen();
            MoveBlockRef(tr,active,new Point3d(grid.Right,grid.Bottom,0));
            report.plan = new[] {grid.Right,grid.Bottom};
        }

        private static void FitLabel(MText label, Point3d right, double width, double height,
            double nominal, bool singleLine = false)
        {
            label.UpgradeOpen();
            label.Rotation = 0;
            label.Attachment = AttachmentPoint.MiddleRight;
            label.Width = singleLine ? 0 : width;
            label.Location = right;
            label.TextHeight = nominal;
            for (int i = 0; i < 12; ++i)
            {
                if (label.ActualWidth > 0 && label.ActualWidth <= width+.001 &&
                    label.ActualHeight > 0 && label.ActualHeight <= height+.001) return;
                label.TextHeight *= .93;
            }
            throw new InvalidOperationException("Sheet lettering does not fit the titleblock cell.");
        }

        private static void MakeElectricalBorder(string target, TitleblockGrid grid)
        {
            // Work only on the private staging copy. Preserve unrelated
            // attributes, geometry, the off-page sample and the original DWG.
            string input = Path.Combine(Path.GetDirectoryName(target), "x-TB.dwg");
            using (var db = new Database(false, true))
            {
                db.ReadDwgFile(input, FileOpenMode.OpenForReadAndAllShare, true, null);
                db.CloseInput(true);
                using (var tr = db.TransactionManager.StartTransaction())
                {
                    var blocks = (BlockTable)tr.GetObject(db.BlockTableId, OpenMode.ForRead);
                    var model = (BlockTableRecord)tr.GetObject(blocks[BlockTableRecord.ModelSpace], OpenMode.ForRead);
                    var fields = FindSheetAttributes(tr, model, grid);
                    if (fields.title == null) throw new InvalidOperationException("Titleblock attributes changed during setup.");
                    foreach (var field in new[] {fields.title, fields.number})
                    {
                        field.UpgradeOpen();
                        field.Invisible = true;
                        field.TextString = "";
                        if (field.IsMTextAttribute)
                        {
                            using (var mt = field.MTextAttribute)
                            {
                                mt.Contents = "";
                                field.MTextAttribute = mt;
                            }
                        }
                    }
                    tr.Commit();
                }
                db.SaveAs(target, DwgVersion.Current);
            }
        }
    }
}
