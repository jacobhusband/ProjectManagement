from pathlib import Path
from concurrent.futures import ThreadPoolExecutor
import shutil
import schwab_scope
import re
CODES = 'MEP1.1 E1.0 E1.1 E2.1 E2.2 E2.3 E2.4 E3.1 E4.1 E4.2 E5.1 E5.2 E5.3 E5.4 E5.5 E6.1'.split()

def references(folder, base):
    prefix = base[2:base.lower().rindex("_bs")]
    files = [p.name for p in Path(folder).iterdir() if p.is_file() and not p.is_symlink()]
    def select(pattern):
        matches = [n for n in files if re.fullmatch(pattern, n, re.I)]
        if len(matches)>1:
            matches = [n for n in matches if "(e)" in n.lower()]
        return matches[0] if len(matches)==1 else None
    lead = re.escape(prefix)+r" .+"
    inputs = {"Branch-RCP.dwg":select(lead+r" CL(?: [(]E[)])?[.]dwg"),
              "Branch-Demo.dwg":select(lead+r" DE(?: [(]E[)])?[.]dwg"),
              "roof plan.png":select(r"roof plan[.]png")}
    desk = [select(r"dual greeter desk *"+str(i)+r"[.]png") for i in range(1,5)]
    if all(desk):
        inputs.update({f"Greeter{i}.png":n for i,n in enumerate(desk,1)})
    return {k:v for k,v in inputs.items() if v}


def scope(inputs, demo=False, roof=None, desk=None):
    codes = list(CODES)
    if not demo:
        codes.remove("E1.0")
    if not (roof if roof is not None else "roof plan.png" in inputs):
        codes.remove("E2.4")
    if desk if desk is not None else "Greeter4.png" in inputs:
        codes.insert(-1,"E5.6")
    return codes


def generate(run, source, out, codes, center, width=16.7, prototype=False, evidence=None):
    shaded = set()

    def one(code):
        layout = {'E5.6':'E6.1 ENERGY CALCULATIONS','E1.0': 'E2.2', 'E2.4': 'E2.5', 'E4.1': 'E4.1 ELECTRICAL SPECIFICATIONS', 'E4.2': 'E4.2 ELECTRICAL SPECIFICATIONS', 'E5.1': 'E5.1 TELECOMMUNICATIONS', 'E6.1': 'E6.1 ENERGY CALCULATIONS'}.get(code, code)
        key = 'E6.1' if code=='E5.6' else 'E2.1' if code.startswith('E2') or code == 'E1.0' else 'E4.1' if code == 'E4.2' else 'E_MEP1.1' if code == 'MEP1.1' else code
        f = out / (code + '.dwg')
        files = ['Xrefs/Branch-TB.dwg']
        if code in ['E1.1', 'MEP1.1']:
            files.append('Xrefs/Branch-RCP.dwg')
        if code == 'E1.0':
            files.append('Xrefs/Branch-Demo.dwg')
        if code in ['E2.2', 'E5.2']:
            files.append('Xrefs/Branch-Base.dwg')
        x, y = center
        if code != 'E2.1':
            options = schwab_scope.setup(evidence, out/"Xrefs"/"Branch-Base.dwg", out/"Xrefs"/"Branch-RCP.dwg") if code in schwab_scope.PLAN_CODES else {}
            res = run(source[key], dict(Operation='setup-apply', Files=files, Output=str(f), Setup=dict(SchwabPowerOnly=True, SheetNumber=code, TargetLayoutName=layout, ViewTitle="prototype" if prototype else "", ExactViewport=dict(Width=width,ViewTargetX=x, ViewTargetY=y), **options)))
            if res.get("shaded"):
                shaded.add(code)
            if res.get('layout') != code:
                raise ValueError('Missing ' + code)
        run(f, dict(Operation='plot-review', Output=str(out / code), Width=42, Height=30, Layouts=[code]))
    with ThreadPoolExecutor(4) as pool:
        jobs = {k: pool.submit(one, k) for k in codes}
        for job in jobs.values():
            job.result()
    return shaded


def build(account, paths, project_id, selection, autocad_path, notify, options=None):
    import cad_accounts as accounts
    import project_setup_cad as cad
    import project_setup
    import tempfile
    import pymupdf
    target = Path(paths["electricalFolder"]) / "Schwab working set"
    if target.exists():
        raise FileExistsError(f"Existing set left unchanged: {target}")
    xrefs = Path(paths["xrefsFolder"])
    if accounts.power_inputs(account,xrefs,project_id)!=selection:
        raise ValueError("Refresh the branch selection.")
    options = options or {}
    inputs = references(xrefs, selection["base"])
    codes = scope(inputs, options.get("demo",False), options.get("roof"), options.get("desk"))
    for code,key in [("E1.1","Branch-RCP.dwg"),("E1.0","Branch-Demo.dwg"),("E2.4","roof plan.png"),("E5.6","Greeter4.png")]:
        if code in codes and key not in inputs:
            raise ValueError("Missing or ambiguous reference for "+code)
        if code not in codes:
            inputs.pop(key,None)
    if "E5.6" not in codes:
        inputs = {k:v for k,v in inputs.items() if not k.startswith("Greeter")}
    with tempfile.TemporaryDirectory(prefix="branch-set-") as tmp:
        root = Path(tmp)
        result = accounts.clean_power(account, dict(paths, electricalFolder=tmp), project_id,
                                      selection, autocad_path, notify)
        out = Path(result["electricalFolder"])
        center = result["cleanup"]["center"]
        shutil.copyfile(out / accounts.POWER, out / "E2.1.dwg")
        # Preserve the relative base name used by nested reflected ceiling references.
        shutil.copyfile(out/"Xrefs"/"Branch-Base.dwg",out/"Xrefs"/selection["base"])
        for dest,name in inputs.items():
            shutil.copyfile(xrefs/name, out/"Xrefs"/dest)
        shutil.copytree(out/"Xrefs",root/"Xrefs",dirs_exist_ok=True)
        sources = {}
        for sheet in account["sheets"]:
            name = sheet["fileName"]
            key = name.split()[0]
            if key in sources:
                raise ValueError("Ambiguous source sheet " + key)
            sources[key] = root / name
            shutil.copyfile(Path(account["folder"])/name, sources[key])
        acad = Path(cad.resolve_accoreconsole(autocad_path))
        dll = cad.clean_drawings.plugin_for(acad)
        def run(f, job):
            return cad.clean_drawings.run_worker(acad,dll,f,job,root)
        notify(f"Preparing and plotting the {len(codes)}-sheet Schwab working set...")
        evidence = result["cleanup"]["scopeEvidence"]
        shaded = generate(run,sources,out,codes,center,result["cleanup"]["width"],options.get("prototype",True),evidence)
        if result["cleanup"].get("shaded"):
            shaded.add("E2.1")
        unverified = sorted(schwab_scope.PLAN_CODES - shaded)
        review = (" Check unshaded plans manually " + ", ".join(unverified)) if unverified else " Verify E-EXISTING-REVIEW on all plan sheets."
        pdf = out / "Working set.pdf"
        with pymupdf.open() as merged:
            for code in codes:
                with pymupdf.open(out/code/"0000.pdf") as page:
                    if len(page)!=1 or str(project_id) not in page[0].get_text():
                        raise ValueError("Check titleblock for "+code)
                    merged.insert_pdf(page)
            merged.save(pdf)
        target.mkdir(parents=True,exist_ok=False)
        (target/"Xrefs").mkdir()
        copied = []
        for f in [*(out/"Xrefs").glob("*"),*(out/(code+".dwg") for code in codes),pdf]:
            if f.suffix.lower() not in {".pdf",".png",".jpeg",".dwg"}:
                continue
            dest=target/f.relative_to(out)
            project_setup._copy_no_overwrite(f,dest)
            copied.append(str(dest))
    return dict(status="success",electricalFolder=str(target),copied=copied,created=[str(target)],
                skipped=[],failed=[],scopeEvidence=evidence, shaded=sorted(shaded),
                message=f"{len(codes)} working sheets created. Review notes and pending site design."+review)
