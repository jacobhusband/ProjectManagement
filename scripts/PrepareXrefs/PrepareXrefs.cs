using System;
using System.Collections.Generic;
using System.IO;
using System.Linq;
using Autodesk.AutoCAD.DatabaseServices;
using Autodesk.AutoCAD.Runtime;
using Autodesk.AutoCAD.ApplicationServices.Core;

namespace Acies.PrepareXrefs
{
    public class Commands
    {
        [CommandMethod("ACIESPREPAREXREFS")]
        public static void Prepare()
        {
            var editor = Application.DocumentManager.MdiActiveDocument.Editor;
            try
            {
                var source = Environment.GetEnvironmentVariable("ACIES_XREF_SOURCE");
                var output = Environment.GetEnvironmentVariable("ACIES_XREF_OUTPUT");
                var searchRoot = Environment.GetEnvironmentVariable("ACIES_XREF_SEARCH_ROOT");
                var package = Environment.GetEnvironmentVariable("ACIES_XREF_PACKAGE") == "1";
                var worker = new Worker(Path.GetDirectoryName(output), searchRoot, package, true);
                try { worker.Process(source, output); }
                catch (BindFailedException problem)
                {
                    // A failed bind leaves the in-memory drawings unusable, so start over from the
                    // originals with prefixed names, which some drawings need to bind at all.
                    editor.WriteMessage("\nPROGRESS: WARNING: Binding with merged names failed (" + problem.Message + "). Retrying with prefixed names.\n");
                    worker = new Worker(Path.GetDirectoryName(output), searchRoot, package, false);
                    worker.Process(source, output);
                }
                // A success file, rather than Core Console's exit code, gates delivery.
                File.WriteAllText(output + ".ready", "Prepared successfully");
                editor.WriteMessage("\nACIES_XREF_PREPARED: " + worker.Bound + " bound; " + worker.Exploded + " modelspace references exploded.\n");
            }
            catch (System.Exception error)
            {
                editor.WriteMessage("\nPROGRESS: ERROR: XREF preparation failed: " + error.Message + "\n");
            }
        }
    }

    // A reference that cannot be faithfully bound and exploded. As a nested dependency it stays
    // attached as an XREF; as the selected drawing it still fails, since nothing else can carry it.
    internal sealed class UnbindableException : InvalidOperationException
    {
        public UnbindableException(string message) : base(message) { }
    }

    internal sealed class BindFailedException : InvalidOperationException
    {
        public BindFailedException(string message) : base(message) { }
    }

    internal sealed class Worker
    {
        private readonly string temp;
        private readonly string searchRoot;
        private readonly bool package;
        private readonly bool insertBind;
        private readonly Dictionary<string, string> completed = new Dictionary<string, string>(StringComparer.OrdinalIgnoreCase);
        private readonly HashSet<string> active = new HashSet<string>(StringComparer.OrdinalIgnoreCase);
        private readonly Dictionary<string, string> unbindable = new Dictionary<string, string>(StringComparer.OrdinalIgnoreCase);
        public int Bound;
        public int Exploded;

        public Worker(string temp, string searchRoot, bool package, bool insertBind)
        {
            this.temp = temp; this.searchRoot = searchRoot; this.package = package; this.insertBind = insertBind;
        }

        private bool Available(string candidate) => File.Exists(candidate) && (!package ||
            Path.GetFullPath(candidate).StartsWith(Path.GetFullPath(searchRoot).TrimEnd(Path.DirectorySeparatorChar) + Path.DirectorySeparatorChar,
                StringComparison.OrdinalIgnoreCase));

        private static IEnumerable<string> SafeEnumerateMatchingFiles(string rootDir, string fileName)
        {
            var pending = new Stack<string>();
            pending.Push(rootDir);
            while (pending.Count > 0)
            {
                var current = pending.Pop();
                IEnumerable<string> files;
                try { files = Directory.EnumerateFiles(current); }
                catch (UnauthorizedAccessException) { continue; }
                catch (PathTooLongException) { continue; }
                catch (IOException) { continue; }
                foreach (var file in files)
                {
                    if (string.Equals(Path.GetFileName(file), fileName, StringComparison.OrdinalIgnoreCase))
                        yield return file;
                }
                IEnumerable<string> subdirs;
                try { subdirs = Directory.EnumerateDirectories(current); }
                catch (UnauthorizedAccessException) { continue; }
                catch (PathTooLongException) { continue; }
                catch (IOException) { continue; }
                foreach (var subdir in subdirs)
                {
                    try
                    {
                        if ((File.GetAttributes(subdir) & FileAttributes.ReparsePoint) != 0)
                            continue;
                    }
                    catch (System.Exception) { continue; }
                    pending.Push(subdir);
                }
            }
        }

        private string Resolve(string owner, string reference)
        {
            if (string.IsNullOrWhiteSpace(reference)) return null;
            var relative = reference.Trim().Replace('/', Path.DirectorySeparatorChar);
            var ownerDir = Path.GetDirectoryName(owner) ?? "";
            string fileName = null;
            try { fileName = Path.GetFileName(relative); }
            catch (ArgumentException) { return null; }
            try
            {
                var candidate = Path.GetFullPath(Path.Combine(ownerDir, relative));
                if (Available(candidate)) return candidate;
            }
            catch (System.Exception) { }
            if (!string.IsNullOrEmpty(fileName))
            {
                try
                {
                    var candidate = Path.Combine(ownerDir, fileName);
                    if (Available(candidate)) return candidate;
                }
                catch (System.Exception) { }
            }
            // Old architect absolute paths are common in ZIPs. Only accept an unambiguous match.
            if (!string.IsNullOrEmpty(searchRoot) && !string.IsNullOrEmpty(fileName) && Directory.Exists(searchRoot))
            {
                var matches = SafeEnumerateMatchingFiles(searchRoot, fileName).Take(2).ToArray();
                if (matches.Length == 1) return matches[0];
                if (matches.Length > 1) throw new InvalidOperationException("Ambiguous reference '" + reference + "' in " + owner);
            }
            return null;
        }

        private static bool IsXrefOrOverlay(BlockTableRecord block) =>
            block != null && (block.IsFromExternalReference || block.IsFromOverlayReference);

        private static bool HasSpatialClip(Transaction tr, BlockReference insert)
        {
            if (insert == null || insert.ExtensionDictionary.IsNull) return false;
            var dict = tr.GetObject(insert.ExtensionDictionary, OpenMode.ForRead) as DBDictionary;
            return dict != null && dict.Contains("ACAD_FILTER");
        }

        private void DetachMissing(Database db, string source)
        {
            var missingXrefs = new List<ObjectId>();
            var missingMedia = new HashSet<ObjectId>();
            using (var tr = db.TransactionManager.StartTransaction())
            {
                foreach (ObjectId id in (BlockTable)tr.GetObject(db.BlockTableId, OpenMode.ForRead))
                {
                    var block = (BlockTableRecord)tr.GetObject(id, OpenMode.ForRead);
                    if (IsXrefOrOverlay(block))
                    {
                        if (!block.IsDependent && block.GetBlockReferenceIds(true, false).Count > 0 && Resolve(source, block.PathName) == null)
                        {
                            missingXrefs.Add(id);
                            ReportDetached("XREF", block.PathName, source);
                        }
                        continue;
                    }
                    if (block.IsDependent) continue;
                    foreach (ObjectId entityId in block)
                    {
                        var entity = tr.GetObject(entityId, OpenMode.ForRead);
                        ObjectId definitionId;
                        string path;
                        if (entity is RasterImage image && !(entity is Wipeout))
                        {
                            definitionId = image.ImageDefId;
                            if (definitionId.IsNull) continue;
                            path = ((RasterImageDef)tr.GetObject(definitionId, OpenMode.ForRead)).SourceFileName;
                        }
                        else if (entity is UnderlayReference underlay)
                        {
                            definitionId = underlay.DefinitionId;
                            if (definitionId.IsNull) continue;
                            path = ((UnderlayDefinition)tr.GetObject(definitionId, OpenMode.ForRead)).SourceFileName;
                        }
                        else continue;
                        if (Resolve(source, path) != null) continue;
                        entity.UpgradeOpen();
                        entity.Erase();
                        if (missingMedia.Add(definitionId)) ReportDetached("image/underlay", path, source);
                    }
                }
                foreach (var id in missingMedia) tr.GetObject(id, OpenMode.ForWrite).Erase();
                tr.Commit();
            }
            foreach (var id in missingXrefs) db.DetachXref(id);
        }

        private static void ReportDetached(string kind, string path, string source)
        {
            Application.DocumentManager.MdiActiveDocument.Editor.WriteMessage(
                "\nPROGRESS: Detached missing " + kind + " '" + path + "' from " + source + "\n");
        }

        public string Process(string source, string requestedOutput = null)
        {
            source = Path.GetFullPath(source);
            if (completed.TryGetValue(source, out var cached)) return cached;
            if (unbindable.TryGetValue(source, out var reason)) throw new UnbindableException(reason);
            // Only nested dependencies get bound; the selected drawing (explicit output) is just saved.
            var nested = requestedOutput == null;
            if (!active.Add(source)) throw new InvalidOperationException("Circular XREF dependency: " + source);
            if (active.Count > 64) throw new InvalidOperationException("XREF nesting exceeds 64 drawings: " + source);
            var output = requestedOutput ?? Path.Combine(temp, Guid.NewGuid().ToString("N") + ".dwg");
            using (var db = new Database(false, true))
            {
                db.ReadDwgFile(source, FileOpenMode.OpenForReadAndAllShare, false, null);
                db.CloseInput(true);
                var previous = HostApplicationServices.WorkingDatabase;
                try
                {
                    HostApplicationServices.WorkingDatabase = db;
                    DetachMissing(db, source);
                    Ole2FrameSanitizer.EraseDegenerate(db, Application.DocumentManager.MdiActiveDocument?.Editor);
                    var refs = new Dictionary<ObjectId, string>();
                    var media = new HashSet<ObjectId>();
                    using (var tr = db.TransactionManager.StartTransaction())
                    {
                        foreach (ObjectId id in (BlockTable)tr.GetObject(db.BlockTableId, OpenMode.ForRead))
                        {
                            var block = (BlockTableRecord)tr.GetObject(id, OpenMode.ForRead);
                            // Cached nested definitions can report IsDependent=false before reload.
                            // Only definitions with inserts in this database are direct dependencies.
                            if (IsXrefOrOverlay(block) && !block.IsDependent && block.GetBlockReferenceIds(true, false).Count > 0)
                            {
                                if (block.IsUnloaded) throw new InvalidOperationException("Unloaded XREF '" + block.Name + "' in " + source + ". Load it before preparation.");
                                refs.Add(id, Resolve(source, block.PathName) ??
                                    throw new FileNotFoundException("Reference disappeared during preparation: " + block.PathName));
                            }
                            if (!IsXrefOrOverlay(block) && !block.IsDependent)
                                foreach (ObjectId entityId in block)
                                {
                                    var entity = tr.GetObject(entityId, OpenMode.ForRead);
                                    if ((entity is RasterImage && !(entity is Wipeout)) || entity is UnderlayReference)
                                    {
                                        // A nested reference with media cannot be bound in Core Console. The selected
                                        // drawing is only saved, so its images (e.g. title block logos) stay attached.
                                        if (nested)
                                            throw new UnbindableException("External image or underlay in " + source + ". Prepare this drawing manually to preserve its supporting media.");
                                        var definitionId = entity is RasterImage image ? image.ImageDefId : ((UnderlayReference)entity).DefinitionId;
                                        if (!definitionId.IsNull) media.Add(definitionId);
                                    }
                                    // AutoCAD refuses to bind an XREF holding proxy (e.g. AEC) objects.
                                    if (nested && entity is ProxyEntity)
                                        throw new UnbindableException("Proxy objects in " + source + " cannot be bound.");
                                }
                        }
                        // Drop the saved folder so each image resolves by file name beside the delivered DWG.
                        foreach (var id in media)
                        {
                            var definition = tr.GetObject(id, OpenMode.ForWrite);
                            var path = definition is RasterImageDef imageDef ? imageDef.SourceFileName : ((UnderlayDefinition)definition).SourceFileName;
                            var fileName = Path.GetFileName(path);
                            // ".\logo.png" already resolves beside the drawing.
                            if (string.IsNullOrEmpty(fileName) || fileName == path || path == "." + Path.DirectorySeparatorChar + fileName) continue;
                            var console = Application.DocumentManager.MdiActiveDocument.Editor;
                            try
                            {
                                if (definition is RasterImageDef rasterDef) rasterDef.SourceFileName = fileName;
                                else ((UnderlayDefinition)definition).SourceFileName = fileName;
                                console.WriteMessage("\nPROGRESS: Removed saved path from image/underlay '" + path + "'\n");
                            }
                            catch (Autodesk.AutoCAD.Runtime.Exception error)
                            {
                                console.WriteMessage("\nPROGRESS: WARNING: Kept saved path of image/underlay '" + path + "' (" + error.Message + ")\n");
                            }
                        }
                        tr.Commit();
                    }

                    foreach (var item in refs.ToArray())
                    {
                        string child;
                        try { child = Process(item.Value); }
                        catch (UnbindableException problem)
                        {
                            // Keep the reference attached instead of losing its display. It resolves
                            // by file name from Xrefs once the drawing is transferred there.
                            var childPath = Path.GetFullPath(item.Value);
                            active.Remove(childPath);
                            unbindable[childPath] = problem.Message;
                            refs.Remove(item.Key);
                            var console = Application.DocumentManager.MdiActiveDocument.Editor;
                            console.WriteMessage("\nPROGRESS: WARNING: Left XREF '" + Path.GetFileName(childPath) + "' attached: " + problem.Message + "\n");
                            console.WriteMessage("\nACIES_XREF_KEPT: " + childPath + "\n");
                            continue;
                        }
                        using (var tr = db.TransactionManager.StartTransaction())
                        {
                            ((BlockTableRecord)tr.GetObject(item.Key, OpenMode.ForWrite)).PathName = child;
                            tr.Commit();
                        }
                    }
                    if (refs.Count > 0)
                    {
                        var ids = new ObjectIdCollection(refs.Keys.ToArray());
                        // ReloadXrefs alone picks up the repointed paths. Following it with ResolveXrefs
                        // makes BindXrefs fail with eWasErased on drawings that carry AEC objects.
                        db.ReloadXrefs(ids);
                        using (var tr = db.TransactionManager.StartTransaction())
                        {
                            foreach (var id in refs.Keys)
                            {
                                var block = (BlockTableRecord)tr.GetObject(id, OpenMode.ForRead);
                                if (!block.IsResolved) throw new InvalidOperationException("Cannot resolve XREF '" + block.Name + "' in " + source);
                            }
                            tr.Commit();
                        }
                        try { db.BindXrefs(ids, insertBind); }
                        catch (Autodesk.AutoCAD.Runtime.Exception error)
                        {
                            throw new BindFailedException(error.Message);
                        }
                        using (var tr = db.TransactionManager.StartTransaction())
                        {
                            foreach (var id in refs.Keys)
                            {
                                var block = (BlockTableRecord)tr.GetObject(id, OpenMode.ForRead);
                                if (IsXrefOrOverlay(block)) throw new InvalidOperationException("XREF failed to bind: " + block.Name);
                            }
                            var table = (BlockTable)tr.GetObject(db.BlockTableId, OpenMode.ForRead);
                            var model = (BlockTableRecord)tr.GetObject(table[BlockTableRecord.ModelSpace], OpenMode.ForWrite);
                            var console = Application.DocumentManager.MdiActiveDocument?.Editor;
                            foreach (ObjectId id in model.Cast<ObjectId>().ToArray())
                            {
                                var insert = tr.GetObject(id, OpenMode.ForRead) as BlockReference;
                                if (insert == null || !refs.ContainsKey(insert.BlockTableRecord)) continue;
                                var definition = (BlockTableRecord)tr.GetObject(insert.BlockTableRecord, OpenMode.ForRead);
                                // Exploding a clipped block drops its ACAD_FILTER SpatialFilter boundary and exposes
                                // geometry outside the clip region. Leave it bound as a block so clipping is preserved.
                                if (HasSpatialClip(tr, insert))
                                {
                                    console?.WriteMessage(
                                        "\nPROGRESS: Kept bound clipped XREF '" + definition.Name + "' as a block to preserve its clip boundary.\n");
                                    continue;
                                }
                                LayerTableRecord lockedLayer = null;
                                try
                                {
                                    if (!insert.LayerId.IsNull)
                                    {
                                        var layer = tr.GetObject(insert.LayerId, OpenMode.ForRead) as LayerTableRecord;
                                        if (layer != null && layer.IsLocked)
                                        {
                                            layer.UpgradeOpen();
                                            layer.IsLocked = false;
                                            lockedLayer = layer;
                                        }
                                    }
                                    insert.UpgradeOpen();
                                    using (var pieces = new DBObjectCollection())
                                    {
                                        insert.Explode(pieces);
                                        try
                                        {
                                            if (pieces.Count == 0 && definition.Cast<ObjectId>().Any())
                                                throw new InvalidOperationException("Explosion produced no geometry in " + source);
                                            foreach (DBObject piece in pieces)
                                            {
                                                if (!(piece is Entity entity)) throw new InvalidOperationException("Unsupported exploded object in " + source);
                                                model.AppendEntity(entity);
                                                tr.AddNewlyCreatedDBObject(entity, true);
                                            }
                                        }
                                        finally { foreach (DBObject piece in pieces) if (piece.ObjectId.IsNull) piece.Dispose(); }
                                    }
                                    insert.Erase();
                                    Exploded++;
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
                            tr.Commit();
                        }
                        Bound += refs.Count;
                    }
                    db.SaveAs(output, DwgVersion.Current);
                }
                finally { HostApplicationServices.WorkingDatabase = previous; }
            }
            active.Remove(source);
            completed.Add(source, output);
            return output;
        }
    }
}
