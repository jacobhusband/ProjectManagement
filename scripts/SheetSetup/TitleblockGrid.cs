using System;
using System.Collections.Generic;
using System.Linq;

namespace Acies.SheetSetup
{
    // One nonplot layer, in paper inches. An outer frame surrounds five
    // drafting bays separated by four narrow, equal gutters.
    public sealed class TitleblockGrid
    {
        public double Left, Bottom, Right, Top, FrameRight;
        private readonly List<(double x, double y0, double y1)> verticals = new List<(double, double, double)>();
        private readonly List<(double y, double x0, double x1)> horizontals = new List<(double, double, double)>();

        public void Add(double x, double y, double u, double v)
        {
            if (Math.Abs(x-u) < .001 && Math.Abs(y-v) > 12)
                verticals.Add((x, Math.Min(y,v), Math.Max(y,v)));
            if (Math.Abs(y-v) < .001 && Math.Abs(x-u) > 20)
                horizontals.Add((y, Math.Min(x,u), Math.Max(x,u)));
        }

        public bool TryMatch()
        {
            // Reject partial, duplicated and ambiguous borders. Short registration
            // marks were filtered above. The outside two lines belong to the frame.
            if (verticals.Count != 12) return false;
            var lines = verticals.OrderBy(l => l.x).ToArray();
            var a = lines[0];
            var b = lines[11];
            if (Math.Abs(a.y0-b.y0) > .01 || Math.Abs(a.y1-b.y1) > .01 ||
                Math.Abs(a.x) > .05 || Math.Abs(a.y0) > .05 ||
                !new[] {a.y0,a.y1}.All(y => horizontals.Any(h => Math.Abs(h.y-y) < .01 &&
                    Math.Abs(h.x0-a.x) < .01 && Math.Abs(h.x1-b.x) < .01))) return false;

            Left = lines[1].x;
            FrameRight = b.x;
            Right = lines[10].x;
            Bottom = lines[1].y0;
            Top = lines[1].y1;
            double bay = lines[2].x - Left, gutter = lines[3].x - lines[2].x;
            if (bay < 4 || bay > 8 || gutter < .1 || gutter > .5 ||
                Left-a.x < .2 || Left-a.x > 2 || b.x-Right < 2 || b.x-Right > 7 ||
                Bottom <= a.y0 || Bottom-a.y0 > 2 || Top >= a.y1 || a.y1-Top > 2) return false;
            for (int i = 1; i <= 10; ++i)
            {
                if (Math.Abs(lines[i].y0-Bottom) > .01 || Math.Abs(lines[i].y1-Top) > .01) return false;
                if (i == 10) break;
                double expected = i % 2 == 1 ? bay : gutter;
                if (Math.Abs(lines[i+1].x-lines[i].x-expected) > .025) return false;
            }
            return true;
        }
    }
}
