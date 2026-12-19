using System;
using Autodesk.AutoCAD.ApplicationServices.Core;
using Autodesk.AutoCAD.DatabaseServices;
using Autodesk.AutoCAD.EditorInput;
using Autodesk.AutoCAD.Runtime;

namespace Acies.PrepareXrefs
{
    /// <summary>
    /// Removes empty/degenerate AcDbOle2Frame entities (Type == 0, empty UserType,
    /// zero width/height) before AutoCAD Core Console saves a drawing. Headless Core
    /// Console lacks an OLE/MFC host and serializes these ghost frames with Error 151
    /// (eOutOfRange), forcing RECOVER when the saved DWG is reopened.
    /// </summary>
    internal static class Ole2FrameSanitizer
    {
        internal static bool IsDegenerate(Ole2Frame ole)
        {
            if (ole == null) return false;
            try
            {
                if (ole.IsLinked) return false;
                if ((int)ole.Type != 0) return false;
                if (!string.IsNullOrEmpty(ole.UserType)) return false;
                if (ole.WcsWidth > 0.0 || ole.WcsHeight > 0.0) return false;
                return true;
            }
            catch (Autodesk.AutoCAD.Runtime.Exception)
            {
                return false;
            }
        }

        internal static int EraseDegenerate(Database db, Editor ed)
        {
            if (db == null) return 0;
            int erased = 0;

            using (var tr = db.TransactionManager.StartTransaction())
            {
                var bt = (BlockTable)tr.GetObject(db.BlockTableId, OpenMode.ForRead);
                foreach (ObjectId btrId in bt)
                {
                    var btr = tr.GetObject(btrId, OpenMode.ForRead) as BlockTableRecord;
                    if (btr == null || btr.IsFromExternalReference || btr.IsFromOverlayReference || btr.IsDependent) continue;

                    foreach (ObjectId entId in btr)
                    {
                        if (entId.IsErased) continue;
                        var obj = tr.GetObject(entId, OpenMode.ForRead);
                        if (!(obj is Ole2Frame ole) || !IsDegenerate(ole)) continue;

                        LayerTableRecord lockedLayer = null;
                        try
                        {
                            if (!ole.LayerId.IsNull)
                            {
                                var layer = tr.GetObject(ole.LayerId, OpenMode.ForRead) as LayerTableRecord;
                                if (layer != null && layer.IsLocked)
                                {
                                    layer.UpgradeOpen();
                                    layer.IsLocked = false;
                                    lockedLayer = layer;
                                }
                            }

                            ole.UpgradeOpen();
                            ole.Erase();
                            erased++;
                            ed?.WriteMessage(
                                "\nPROGRESS: Removed empty/corrupt OLE frame (" + ole.Handle +
                                ") in '" + btr.Name + "'.\n");
                        }
                        catch (System.Exception ex)
                        {
                            ed?.WriteMessage(
                                "\nPROGRESS: WARNING: Could not remove empty/corrupt OLE frame (" +
                                ole.Handle + ") in '" + btr.Name + "': " + ex.Message + "\n");
                        }
                        finally
                        {
                            if (lockedLayer != null)
                            {
                                try { lockedLayer.IsLocked = true; }
                                catch (System.Exception) { }
                            }
                        }
                    }
                }
                tr.Commit();
            }

            return erased;
        }
    }

    public class SanitizeCommands
    {
        [CommandMethod("PURGEDEGENERATEOLE")]
        public static void PurgeDegenerateOle()
        {
            var doc = Application.DocumentManager.MdiActiveDocument;
            if (doc == null) return;
            var ed = doc.Editor;
            try
            {
                int erased = Ole2FrameSanitizer.EraseDegenerate(doc.Database, ed);
                if (erased > 0)
                {
                    ed.WriteMessage("\n[SanitizeOle] Removed " + erased + " empty/corrupt OLE frame(s).\n");
                }
            }
            catch (System.Exception ex)
            {
                ed.WriteMessage("\n[SanitizeOle] [WARNING] " + ex.Message + "\n");
            }
        }
    }
}
