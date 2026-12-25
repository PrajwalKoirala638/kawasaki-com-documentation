<div align="center">

# 🏍️ Kawasaki Documentation Library 🛠️

### Manuals • Parts Diagrams • Drawings • CAD & 3D Printing Reference Data

![Status](https://img.shields.io/badge/status-actively%20maintained-brightgreen)
![Format](https://img.shields.io/badge/format-PDF-red)
![Use](https://img.shields.io/badge/use-learning%20%7C%20repair%20%7C%20making-blue)
![Made with](https://img.shields.io/badge/scraper-Python%20%2B%20Playwright-yellow)

**👋 Welcome, rider, wrencher, maker, student, and curious human!**

_A free-to-browse, well-organized reference library for Kawasaki motorcycles, ATVs, side-by-sides, watercraft and more, built so you can repair smarter, learn faster, and make things._

</div>

---

## 📚 Table of Contents

1. [🎉 Welcome](#-welcome)
2. [🗂️ What's Inside](#️-whats-inside)
3. [📊 Know Your Data (Stats & Commands)](#-know-your-data-stats--commands)
4. [🚀 Quick Start in 5 Minutes](#-quick-start-in-5-minutes)
5. [🚀 Step-by-Step Getting Started Guide](#-step-by-step-getting-started-guide)
6. [🔎 How to Find the Right Document](#-how-to-find-the-right-document)
7. [📖 How to Read a Parts Diagram](#-how-to-read-a-parts-diagram)
8. [💡 How This Data Can Improve Your Life](#-how-this-data-can-improve-your-life)
9. [📐 From Drawings to CAD](#-from-drawings-to-cad)
10. [🖨️ 3D Printing Guide](#️-3d-printing-guide)
11. [🏭 Manufacturing Guide](#-manufacturing-guide)
12. [🧰 Free Tools You'll Want](#-free-tools-youll-want)
13. [🧮 Searching Everything with the Database](#-searching-everything-with-the-database)
14. [🎓 Project Ideas](#-project-ideas)
15. [🦺 Safety First](#-safety-first)
16. [🤖 Rebuilding or Updating the Library](#-rebuilding-or-updating-the-library)
17. [❓ FAQ](#-faq)
18. [🤝 Contributing](#-contributing)
19. [⚖️ Legal & Disclaimer](#️-legal--disclaimer)
20. [📘 Glossary](#-glossary)

---

## 🎉 Welcome

Whether you just bought your first Mule, you're restoring a classic Ninja in the garage, you're a student learning how real machines are put together, or you're a maker with a 3D printer and big ideas, **this repository is for you**.

Manufacturers publish a huge amount of technical information, but it is scattered across menus, dropdowns and one-diagram-at-a-time downloads. This project **collects it in one place, organizes it with clean, predictable names, and makes it searchable**, so you spend your time _working on your machine_ instead of hunting for the right PDF.

> 💬 **Our goal:** make technical knowledge easy to find, easy to use, and easy to learn from.

### ✨ Highlights

|     | Feature                             | Why it matters                                          |
| --- | ----------------------------------- | ------------------------------------------------------- |
| 📄  | **Manuals & parts diagrams**        | See exactly how things fit together                     |
| 🧩  | **Exploded-view drawings**          | Identify every bolt, bracket, and bushing               |
| 📐  | **Drawings you can trace into CAD** | Start 3D models faster                                  |
| 🖨️  | **3D-printing friendly reference**  | Design brackets, covers, jigs and more                  |
| 🏭  | **Manufacturing-ready thinking**    | Turn ideas into CNC, laser-cut or sheet-metal parts     |
| 🗃️  | **Predictable folders & filenames** | Find anything in seconds                                |
| 🔁  | **Reproducible**                    | Rebuild or update the library with the included scraper |

---

## 🗂️ What's Inside

The library is organized by **category → model year → vehicle → document**:

```text
kawasaki-com-documentation/
├── 📄 README.md
├── 🐍 main.py              ← scraper that builds and updates the library
├── ✅ pdf_validate.py      ← deletes corrupt PDFs
├── 📋 requirements.txt
├── 🗄️ kawasaki.db          ← progress database, created on first run
└── 📁 PDFs/
    ├── 🏍️ motorcycle/
    ├── 🏔️ atv/
    ├── 🚜 side_x_side/
    ├── 🚙 nav_ptv/
    ├── 🌊 watercraft/
    └── ⚡ electrification/
        └── 2027/
            └── vehicle_name/
                ├── battery.pdf
                ├── engine.pdf
                ├── throttle.pdf
                └── ...
```

> 📌 **Current snapshot:** the repository holds 22 owner's manuals for 2027 motorcycles. The other categories and parts diagrams appear after you run the scraper.

> 🧭 **Naming rules:** every folder and file uses only lowercase letters, numbers and underscores, so names never break on any operating system, script or website. Example: _"Front Suspension (A)"_ becomes `front_suspension_a`. Diagram file names usually come from the PDF's web address.

### 🏷️ Vehicle categories

| Folder             | Emoji | What you'll find                                |
| ------------------ | ----- | ----------------------------------------------- |
| `motorcycle/`      | 🏍️    | Sport, cruiser and other two-wheeled models     |
| `atv/`             | 🏔️    | All-terrain vehicles                            |
| `side_x_side/`     | 🚜    | Utility and recreation UTVs (Mule, Teryx, etc.) |
| `nav_ptv/`         | 🚙    | NAV® personal transport vehicles                |
| `watercraft/`      | 🌊    | Jet Ski® watercraft                             |
| `electrification/` | ⚡    | Electric and hybrid models                      |

### 🧾 Types of documents

| Type                                   | What it's for                                                   | Skill level     |
| -------------------------------------- | --------------------------------------------------------------- | --------------- |
| 🧩 **Parts diagrams (exploded views)** | Identify parts, order the right ones, understand assembly order | 🟢 Beginner     |
| 📘 **Owner's manuals**                 | Operation, safety, maintenance schedules, fluids                | 🟢 Beginner     |
| 🔧 **Service manuals**                 | Torque specs, adjustments, disassembly procedures               | 🟡 Intermediate |
| 📐 **Drawings**                        | Shapes, proportions and layouts you can trace for CAD           | 🟡 Intermediate |
| 🧊 **CAD models**                      | Ready-to-use 3D geometry for printing and manufacturing         | 🔴 Advanced     |

---

## 📊 Know Your Data (Stats & Commands)

Numbers change as the library grows, so instead of a stale table, use these one-liners to get **live statistics** about your copy. 🧮

```bash
# 📦 How many PDFs do I have?
find PDFs -name "*.pdf" | wc -l

# 💾 How big is the whole library?
du -sh PDFs

# 🗂️ Which categories exist?
find PDFs -mindepth 1 -maxdepth 1 -type d | sort

# 📊 PDFs per category
for d in PDFs/*/; do echo "$d  $(find "$d" -name '*.pdf' | wc -l)"; done

# 📅 PDFs per model year
find PDFs -mindepth 2 -maxdepth 2 -type d | sort

# 🏆 The 10 biggest files
find PDFs -name "*.pdf" -printf "%s %p\n" | sort -nr | head -10
```

**On macOS?** Replace the `-printf` command with:

```bash
find PDFs -name "*.pdf" -exec ls -lS {} + | head -10
```

### 🧠 Make your own dashboard

If you work in Python, here is a tiny script that prints a summary table:

```python
from pathlib import Path
from collections import Counter

root = Path("PDFs")
by_category = Counter(p.parts[1] for p in root.rglob("*.pdf"))
total_mb = sum(p.stat().st_size for p in root.rglob("*.pdf")) / 1_048_576

print(f"Total PDFs: {sum(by_category.values())}  |  Size: {total_mb:.1f} MB\n")
for category, count in by_category.most_common():
    print(f"{category:<20} {count:>6}")
```

---

## 🚀 Quick Start in 5 Minutes

### 1️⃣ Get the files

```bash
git clone https://github.com/PrajwalKoirala638/kawasaki-com-documentation.git
cd kawasaki-com-documentation
```

> 💡 **Tip:** the library can be large. If you only want part of it, download a single category or a single PDF straight from the GitHub web page.

### 2️⃣ Find your vehicle

Browse the folders: `PDFs/<category>/<year>/<vehicle>/`.

### 3️⃣ Open a diagram

Double-click any PDF. Use your PDF viewer's **search (Ctrl/Cmd + F)** and **zoom** to explore. Parts diagrams are line drawings, so they stay sharp when you zoom in.

### 4️⃣ Write down what you need

Note the **part name, callout number, and your model code** (see below), then order it, plan the repair, or model it.

---

## 🚀 Step-by-Step Getting Started Guide

Follow these steps to clone the archive and run the collector headlessly on an Ubuntu or Debian server without a desktop environment.

### 🖥️ Run Headlessly on a Server (No Desktop)

```bash
# Install required applications
sudo apt-get install bash git ghostscript coreutils util-linux findutils grep sed gawk psmisc openssh-client ca-certificates python3 python3-pip python3-venv python3-lxml python3-psutil iputils-ping xvfb nodejs qpdf ffmpeg -y

# Clone the repository
git clone --depth 1 https://github.com/CoreData-Labs/kawasaki-com-documentation

# Enter the folder
cd kawasaki-com-documentation

# Create a virtual environment
python3 -m venv .venv

# Activate the virtual environment
source .venv/bin/activate

# Install the Python packages required by the project.
pip install -r requirements.txt

# Install the required Python packages
pip install playwright pymupdf invisible-playwright

# Install Playwright system dependencies
playwright install --with-deps

# Install Playwright Chromium
playwright install chromium

# Install Invisible-Playwright Engine
invisible-playwright fetch

# Run the script
python3 main.py

# Optional virtual framebuffer fallback:
xvfb-run -a python3 main.py
```

---

## 🔎 How to Find the Right Document

### 🪪 Step 1: know your model code

Each vehicle has a **model code** (for example `KSK030AVFNN` for a Mule PRO-MX or `BR125NVFNL` for a Z125 PRO). It is usually on the **frame/VIN plate**, in your **owner's manual**, or on your **registration/dealer paperwork**. The year is the **model year**, not necessarily the year you bought it.

### 🔍 Step 2: use the folders

```text
PDFs/motorcycle/2027/klr_650/owners_manual.pdf
PDFs/motorcycle/2027/ninja_500_abs/owners_manual.pdf
```

### 🕵️ Step 3: search by file name

```bash
# every diagram about brakes
find PDFs -iname "*brake*"

# every diagram about the battery, for one year
find PDFs -path "*2027*" -iname "*battery*"
```

### 📑 Step 4: search _inside_ the PDFs

```bash
# install: sudo apt install pdfgrep   |   brew install pdfgrep
pdfgrep -r -i "92001" PDFs        # find a part number anywhere
pdfgrep -r -i "bracket" PDFs      # find every diagram mentioning brackets
```

> 🧠 Many diagrams have the part numbers as real text. If search finds nothing, the page may be an image; see [OCR](#-faq).

---

## 📖 How to Read a Parts Diagram

A parts diagram looks intimidating at first, but it follows a simple pattern:

| Element                       | What it means                                                        |
| ----------------------------- | -------------------------------------------------------------------- |
| 💥 **Exploded view**          | Parts drawn pulled apart along the line they assemble on             |
| 🔢 **Callout numbers**        | Numbers with leader lines pointing to each part                      |
| 📋 **Parts list/table**       | Maps each callout number to a part name, part number and quantity    |
| ➖ **Dashed or dotted lines** | Show where a part slides, bolts or clips into place                  |
| 🔩 **Small hardware**         | Bolts, washers and clips often have their own numbers and quantities |

### ✅ Reading workflow

1. Find the **assembly** you care about (e.g. "Throttle").
2. Locate the **physical part** in the drawing.
3. Read its **callout number**.
4. Look up that number in the parts list to get the **official part number**.
5. Check the **quantity** needed.
6. Note **neighbouring parts** (gaskets, seals, bolts) you should replace at the same time.

> 🛒 **Money-saving habit:** always confirm part numbers against **your exact model code and year**. Similar-looking models often use different parts.

---

## 💡 How This Data Can Improve Your Life

This isn't just a pile of PDFs. It's a toolbox. 🧰 Here are real, practical ways to put it to work.

### 💰 1. Save money on repairs and maintenance

- 🔧 Do **routine jobs yourself** (chain, brake pads, filters, fluids, batteries) with the right part numbers in hand.
- 🧾 **Compare quotes** from shops with the exact parts list, so you can spot padding and ask informed questions.
- 🛒 **Order the right part the first time**, avoiding return shipping, wasted weekends and "wrong bolt" frustration.
- 📦 Buy **small hardware in bulk** once you know exactly which sizes your machine uses.

### 🛡️ 2. Stay safer

- 📘 Learn the **maintenance schedule** so problems are caught early.
- 🔍 Know which components are **safety-critical** (brakes, steering, suspension, fuel, wheels) and leave those to qualified technicians or genuine parts.
- 🧠 Understand how things work, so you notice when something feels wrong.

### 🛍️ 3. Buy used smarter

- 🕵️ Use diagrams to **inspect a used machine**: are all the expected components present?
- 📝 Build a **checklist of parts to verify** before you hand over cash.
- 🧮 Estimate **future repair costs** by looking up what typical wear parts consist of.

### 🏆 4. Restore and customize

- 🎨 Plan **restorations** with the full parts breakdown in front of you.
- 🧩 Understand **assembly order** to avoid breaking clips and brackets.
- ✨ Design **custom accessories** (phone mounts, bag racks, cargo organizers, tool holders) that fit properly.

### 🎓 5. Learn real engineering

- 📐 See how professional engineers split complex machines into **assemblies and sub-assemblies**.
- 🏗️ Study **fasteners, brackets, linkages, bearings and enclosures** in the real world.
- 🧪 Practice **reverse engineering** by measuring a real part and reproducing it in CAD.

### 💼 6. Build skills (and maybe a career)

- 🛠️ Mechanics, technicians, product designers, mechanical engineers and manufacturing engineers all use exactly this kind of documentation.
- 📁 Turn your projects into a **portfolio**: before/after repairs, CAD models, printed parts.
- 🧑‍🏫 Teachers and clubs can use diagrams for **hands-on lessons** and workshops.

### 🌍 7. Reduce waste

- ♻️ **Repair instead of replace**: a 3D-printed clip or machined bushing can save a whole assembly.
- 🌱 Extend the life of vehicles and equipment, which is good for your wallet _and_ the planet.

### 🏘️ 8. Help your community

- 🤝 Run a **repair café** or garage night with printed diagrams.
- 🧑‍🤝‍🧑 Share knowledge with friends, neighbours, clubs and local makerspaces.

---

## 📐 From Drawings to CAD

This is where the library becomes a **launchpad for making**. 🚀

### 🧐 A realistic expectation (please read!)

Parts diagrams are **illustrations for identification**, not fully dimensioned engineering drawings. That means:

- ✅ They are **excellent** for understanding shape, layout, assembly and relationships.
- ✅ They are great as **reference images** and **tracing guides**.
- ⚠️ They usually **do not contain exact dimensions or tolerances**.
- ⚠️ Different drawings may be **drawn to different scales**.

So the best workflow is: **diagram for shape + real measurements for size**. 📏

### 🛣️ Workflow overview

```text
PDF diagram ─► extract vector/image ─► clean up ─► set the scale ─► trace in CAD ─► add measured dimensions ─► test-fit ─► refine
```

### 🪜 Step by step

#### 1) Check whether the PDF is vector or image

```bash
pdfimages -list diagram.pdf     # lists embedded raster images (none = likely pure vector)
pdffonts diagram.pdf            # lists fonts (text is probably real, searchable text)
```

- **Vector PDFs** contain real lines and curves, which makes them the best case for conversion. ✅
- **Image PDFs** are pictures and need tracing or higher-resolution export. 🖼️

#### 2) Convert to an editable format

```bash
# PDF ➜ SVG (keeps vector lines)
pdftocairo -svg -f 1 -l 1 diagram.pdf diagram.svg

# PDF ➜ high-res PNG (for tracing manually or auto-tracing)
pdftoppm -r 300 -png diagram.pdf diagram
```

#### 3) Clean up in a vector editor

Open `diagram.svg` in **Inkscape**:

1. Delete the leader lines, numbers, and neighbouring parts you don't need. 🧹
2. Keep only the **outline of the part** you want.
3. Use _Path → Object to Path_ and _Path → Combine_ to make clean shapes.
4. Save as **SVG** or export **DXF** (File → Save As → _Desktop Cutting Plotter (DXF)_).

#### 4) Set the correct scale 📏

1. **Measure a real feature** on the actual part with calipers (for example, the distance between two bolt holes).
2. In your CAD/vector tool, **scale the drawing** so that same distance matches your measurement.
3. Double-check a **second feature** to confirm the scale is consistent.

#### 5) Bring it into CAD

| Software                              | Import                      | Then...                              |
| ------------------------------------- | --------------------------- | ------------------------------------ |
| 🆓 **FreeCAD**                        | SVG/DXF into a Sketch       | Pad (extrude), Pocket, Fillet        |
| 🆓 **Fusion** (free personal licence) | _Insert → Insert SVG / DXF_ | Extrude, Revolve, Shell              |
| 🆓 **Onshape** (free plan)            | Import DXF                  | Sketch constraints ➜ Extrude         |
| 🆓 **LibreCAD**                       | Open DXF                    | 2D drafting and dimensioning         |
| 🆓 **Blender**                        | Import SVG                  | Great for artistic or display models |

#### 6) Turn it 3D

- ➡️ **Extrude** flat profiles to thickness (brackets, plates, spacers).
- 🔄 **Revolve** profiles into round parts (bushings, knobs, caps).
- 🧱 **Shell** solids into housings and covers.
- 🔩 Add **holes, countersinks and threads** at the dimensions you measured.

#### 7) Verify before you commit

- 🖨️ Print a **cheap test fit** in PLA before cutting metal.
- 📏 Compare against the real part with **calipers**.
- 🔁 Adjust, reprint, repeat. 🙂

### 🎯 Even better: combine diagram + real-world capture

| Technique                                 | Cost      | Best for                         |
| ----------------------------------------- | --------- | -------------------------------- |
| 📏 **Calipers & ruler**                   | $         | Simple brackets, spacers, plates |
| 📸 **Photogrammetry** (phone photos ➜ 3D) | Free to $ | Complex curved shapes            |
| 🔦 **3D scanner**                         | $$        | High accuracy organic shapes     |
| 🧾 **Flat-bed scan of flat parts**        | $         | 2D profiles to trace in CAD      |
| 🧰 **Paper/cardboard template**           | Free      | Quick fit-check before modelling |

### 📝 Pro tips

- Use the **drawing for proportions** and **your measurements for truth**.
- Always **save your CAD in STEP** (universal) and STL/3MF for printing.
- **Name your files clearly**, e.g. `mule_pro_mx_battery_bracket_v3.step`.
- Keep a **log of dimensions** you measured. Your future self will thank you. 🙏

---

## 🖨️ 3D Printing Guide

3D printing is perfect for **small, low-load, non-critical parts**, prototypes and custom accessories.

### ✅ Great things to print

| Category                | Examples                                         |
| ----------------------- | ------------------------------------------------ |
| 🧱 **Covers & trim**    | Plug covers, hole plugs, decorative panels       |
| 📎 **Clips & brackets** | Wire clips, hose holders, light-duty brackets    |
| 🧰 **Garage helpers**   | Tool trays, bolt organizers, parts bins, hooks   |
| 🔧 **Jigs & fixtures**  | Alignment guides, drill guides, holding fixtures |
| 🎛️ **Knobs & caps**     | Non-critical knobs, labels, cable guides         |
| 🏆 **Display models**   | Scale models, desk pieces, teaching aids         |
| 🧪 **Prototypes**       | Test-fit versions before machining metal         |

### 🚫 Do NOT print these as real replacement parts

Printed plastic can fail suddenly, especially with heat, vibration, fuel or load.

| ❌ Avoid                               | Why                                            |
| -------------------------------------- | ---------------------------------------------- |
| 🛑 **Brake components**                | Failure can cause crashes                      |
| 🕹️ **Steering parts**                  | Safety-critical                                |
| 🔩 **Suspension links, wheels, axles** | High, repeated loads                           |
| ⛽ **Fuel system parts**               | Fuel can dissolve or weaken plastic; fire risk |
| 🔥 **Exhaust-adjacent parts**          | Heat can melt printed plastic                  |
| ⚙️ **Engine internals**                | Heat, pressure, oil                            |
| 🪖 **Helmets and protective gear**     | Life-safety equipment                          |

> ⚠️ **Rule of thumb:** _if it failing could hurt someone, don't print it, buy a proper part or have it machined from the correct material._

### 🧪 Choosing a material

| Material       | Strength         | Heat resistance | UV/outdoor   | Best for                                     |
| -------------- | ---------------- | --------------- | ------------ | -------------------------------------------- |
| **PLA**        | Medium           | ❄️ Low          | ❌ Poor      | Prototypes, display, fit-checks              |
| **PETG**       | Good             | 🌤️ Medium       | ✅ OK        | Brackets, covers, general parts              |
| **ABS**        | Good             | 🔥 Higher       | ⚠️ Fair      | Interior or enclosed parts                   |
| **ASA**        | Good             | 🔥 Higher       | ✅ Excellent | **Outdoor** exterior parts                   |
| **Nylon (PA)** | Excellent        | 🔥 Higher       | ⚠️ Fair      | Wear parts, gears, bushings                  |
| **TPU**        | Flexible         | 🌤️ Medium       | ✅ OK        | Gaskets, grommets, bump stops (non-critical) |
| **Resin**      | Detailed/brittle | Varies          | ⚠️ Varies    | Small detailed models                        |

### ⚙️ Starting print settings (adjust for your printer)

| Setting            | Starting point                                           |
| ------------------ | -------------------------------------------------------- |
| Layer height       | 0.2 mm (0.12 mm for fine detail)                         |
| Walls / perimeters | 3–4                                                      |
| Infill             | 25–50% (gyroid or cubic) for functional parts            |
| Top/bottom layers  | 4–6                                                      |
| Orientation        | Print so **layers aren't pulled apart** by the main load |
| Tolerance for fits | Add **0.2–0.4 mm** clearance to mating parts             |

### 🧭 Print workflow

1. 📐 Design or download your model (**STL** or **3MF**).
2. 🔪 Slice it (PrusaSlicer, Cura, OrcaSlicer, Bambu Studio).
3. 🖨️ Print a **small test** first.
4. 📏 Check fit with **calipers**.
5. 🔁 Adjust the CAD and reprint if needed.
6. ✅ Label and store your final file with a **version number**.

### 🎁 Fun printing projects from this data

- 🏍️ **Scale desk models** based on shapes you traced from the drawings.
- 🧰 **Custom organizers** sized exactly to your fasteners.
- 🧩 **Teaching kits**: printed sub-assemblies students can take apart.

---

## 🏭 Manufacturing Guide

Ready to go beyond printing? Here's how to take a design from your screen to a real, durable part. 🔨

### 🗺️ Which process fits?

| Process                         | Good for                                  | Typical file            |
| ------------------------------- | ----------------------------------------- | ----------------------- |
| 🖨️ **FDM / SLA / SLS printing** | Prototypes, custom plastic parts          | STL, 3MF                |
| ⚡ **Laser cutting**            | Flat plates, gaskets, brackets from sheet | DXF, SVG                |
| 💦 **Waterjet cutting**         | Thick flat parts in many materials        | DXF                     |
| 🔩 **CNC milling**              | Precise metal/plastic 3D parts            | STEP                    |
| 🌀 **CNC turning (lathe)**      | Spacers, bushings, shafts, round parts    | STEP                    |
| 📐 **Sheet-metal bending**      | Brackets, covers, guards                  | DXF + bend notes / STEP |
| 🧊 **Casting / moulding**       | Many identical parts                      | STEP + drawings         |

### 📋 Design-for-manufacturing checklist

- ✅ **Material** chosen (e.g. aluminium 6061, mild steel, stainless 304, nylon, acetal)
- ✅ **Tolerances** stated only where they matter (tight tolerances cost more)
- ✅ **Hole sizes** match standard drills, taps and fasteners
- ✅ **Corner radii** match the tool (internal CNC corners can't be perfectly sharp)
- ✅ **Wall thickness** is sufficient for the process
- ✅ **Finish** specified (anodise, powder coat, zinc plate, paint)
- ✅ **Quantity** given when requesting a quote

### 📤 What to send to a manufacturer

| You send           | They need it for                          |
| ------------------ | ----------------------------------------- |
| 🧊 **STEP file**   | Precise 3D geometry                       |
| 📄 **PDF drawing** | Key dimensions, tolerances, notes, finish |
| 📐 **DXF**         | Flat laser/waterjet profiles              |
| 📝 **Notes**       | Material, quantity, finish, deadline      |

### 🧑‍🔧 Where to get it made

- 🏫 **Local makerspaces, universities, community colleges**: affordable access to machines and mentors.
- 🏭 **Local machine shops and fab shops**: ask for a quote and show your drawing.
- 🌐 **Online manufacturing services**: upload a STEP file and receive an instant or fast quote.
- 🧑‍🏭 **Welders and fabricators**: great for brackets, guards and racks.

### 🔬 Reverse-engineering mindset

1. 📸 **Photograph** the part from all sides.
2. 📏 **Measure** it (calipers for lengths/holes, thread gauges for threads).
3. 🧩 **Compare** with the diagram to understand how it mates with neighbouring parts.
4. 🧊 **Model** it in CAD.
5. 🧪 **Prototype** (print or cut cardboard).
6. 🏭 **Manufacture** in the correct material.
7. 🔄 **Test** carefully before relying on it.

---

## 🧰 Free Tools You'll Want

| Purpose            | Tool                                                        | Notes                         |
| ------------------ | ----------------------------------------------------------- | ----------------------------- |
| 📄 View PDFs       | Any PDF viewer, Okular, Evince, Preview                     | Fast and free                 |
| 🔎 Search PDFs     | `pdfgrep`, `pdftotext` (poppler-utils)                      | Command-line search           |
| 🖼️ Convert PDF     | `pdftocairo`, `pdftoppm`, Inkscape                          | PDF ➜ SVG/PNG                 |
| ✏️ Vector editing  | **Inkscape**                                                | Clean up traced drawings      |
| 📐 2D drafting     | **LibreCAD**, FreeCAD Draft                                 | DXF drawings                  |
| 🧊 3D CAD          | **FreeCAD**, **Fusion** (personal), **Onshape**             | Parametric modelling          |
| 🎨 Mesh/art        | **Blender**, **MeshLab**                                    | Mesh repair and visualisation |
| 🖨️ Slicers         | **PrusaSlicer**, **Cura**, **OrcaSlicer**, **Bambu Studio** | Prepare prints                |
| 🗄️ Database viewer | **DB Browser for SQLite**                                   | Browse `kawasaki.db`          |
| 🔤 OCR             | **Tesseract**, `ocrmypdf`                                   | Make image PDFs searchable    |

### 📦 Install the command-line helpers

```bash
# Debian / Ubuntu
sudo apt install poppler-utils pdfgrep inkscape tesseract-ocr ocrmypdf

# macOS (Homebrew)
brew install poppler pdfgrep inkscape tesseract ocrmypdf
```

---

## 🧮 Searching Everything with the Database

The scraper creates `kawasaki.db` the first time it runs. Open it with **DB Browser for SQLite**, or from the terminal:

```bash
sudo apt-get install sqlite3
sqlite3 kawasaki.db
```

### 🧱 Tables

| Table      | Contains                                                                          |
| ---------- | --------------------------------------------------------------------------------- |
| `vehicles` | `id`, `category`, `year`, `folder`, `code`, `parts_done`, `manual_done`           |
| `files`    | `vehicle_id`, `kind` (0 = found on disk, 1 = manual, 2 = diagram), `item`, `file` |

`file` is filled in only when the file name differs from `item`.

### 🔍 Handy queries

```sql
-- 📦 PDFs per category
SELECT v.category, COUNT(*) AS pdfs
FROM files f JOIN vehicles v ON v.id = f.vehicle_id
GROUP BY v.category
ORDER BY pdfs DESC;

-- 🛞 Find every file with "brake" in its name
SELECT v.category, v.year, v.folder, COALESCE(f.file, f.item) AS file_name
FROM files f JOIN vehicles v ON v.id = f.vehicle_id
WHERE file_name LIKE '%brake%';

-- 🏍️ List all vehicles for one year
SELECT folder, code FROM vehicles WHERE year = '2027' ORDER BY folder;

-- ⏳ Vehicles that are not finished yet
SELECT category, year, folder, parts_done, manual_done
FROM vehicles
WHERE COALESCE(parts_done, 0) = 0 OR COALESCE(manual_done, 0) = 0;
```

### 🐍 Use it from Python

```python
import sqlite3

connection = sqlite3.connect("kawasaki.db")
rows = connection.execute(
    "SELECT v.category, v.year, v.folder, COALESCE(f.file, f.item) "
    "FROM files f JOIN vehicles v ON v.id = f.vehicle_id "
    "WHERE COALESCE(f.file, f.item) LIKE ?",
    ("%manual%",),
).fetchall()

for row in rows:
    print("PDFs/" + "/".join(row))
```

---

## 🎓 Project Ideas

### 🟢 Beginner

- 📚 Print your model's **maintenance diagrams** and keep them in the garage.
- 🔖 Make a **laminated cheat sheet** of part numbers you reorder often.
- 🧼 Create a **maintenance log** with part numbers and dates.

### 🟡 Intermediate

- 🧰 Design a **custom tool tray** sized for your vehicle's fasteners.
- 📱 Make a **phone or GPS mount** that matches your handlebar or dash dimensions.
- 🔌 Print a **wiring/cable guide** to tidy accessories.

### 🔴 Advanced

- 🧊 Build a **complete CAD assembly** of a sub-system for study.
- 🏭 Design a **CNC-machined bracket** and compare it with the original.
- 🔬 Create a **teaching model** that shows how a mechanism works.

### 🏫 For teachers and clubs

- 🧪 Reverse-engineering exercise: _measure a real part, model it, print it, compare._
- 📐 Technical-drawing practice: _read diagrams and list the assembly order._
- 🧑‍🔧 Workshop night: _diagnose a "mystery noise" using only the diagrams._

---

## 🦺 Safety First

Your safety matters more than any project. 💛

- 🧠 **Know your limits.** If a job involves brakes, steering, fuel, high voltage (especially on electrified models), or structural parts, use a qualified technician.
- ⚡ **Electrified vehicles can carry dangerous voltages.** Never work on high-voltage components without proper training and equipment.
- 🧤 Use **eye protection, gloves and proper tools**.
- 🔥 Keep an **extinguisher** nearby when working with fuel or hot parts.
- 📖 **Follow the official service manual** and torque specifications for your exact model.
- 🛑 **Never rely on a printed plastic part** for anything safety-critical.
- 🧪 **Test new parts carefully** in a safe environment before regular use.

---

## 🤖 Rebuilding or Updating the Library

The repository includes a Python scraper (`main.py`) that discovers every category, model year, vehicle and diagram, and downloads each PDF **exactly once**.

### ✨ What it does

- 🔁 **Resumable:** stop any time and run again. It continues where it left off.
- 🧠 **Idempotent:** existing PDFs are detected on disk and **never re-downloaded or overwritten**.
- 🗄️ **One database:** progress and metadata live in `kawasaki.db`.
- ✅ **Validates every file:** each download must be a real PDF before it is saved.
- 🏷️ **Deterministic names:** the same diagram always gets the same path.

### 🛠️ Setup

```bash
python3 -m venv .venv
source .venv/bin/activate          # Windows: .venv\Scripts\activate
pip install -r requirements.txt invisible-playwright
invisible-playwright fetch         # downloads the browser (Firefox)
```

### ▶️ Run

```bash
python3 main.py            # manuals, then parts
python3 main.py manuals    # manuals only
python3 main.py parts      # parts diagrams only
```

### 📈 When it finishes

The log shows `SUCCESS` or `FAILED` for each workflow, followed by the total time.

> 🤓 Be kind to the website: run the scraper sparingly, and don't modify it to make requests faster or in parallel.

---

## ❓ FAQ

<details>
<summary><b>🤔 Can I turn a parts diagram directly into a 3D model automatically?</b></summary>

Not reliably. Diagrams are illustrations for identification, not dimensioned drawings. You can trace the 2D shapes and then apply **real measurements** from the physical part. See [From Drawings to CAD](#-from-drawings-to-cad).

</details>

<details>
<summary><b>🔤 A PDF isn't searchable. What do I do?</b></summary>

It may be a scanned image. Run OCR:

```bash
ocrmypdf input.pdf output_searchable.pdf
```

</details>

<details>
<summary><b>📏 How accurate will my CAD model be?</b></summary>

As accurate as your measurements. Use calipers for critical dimensions, and test-fit with a cheap print before making the final part.

</details>

<details>
<summary><b>🛒 Can I sell parts I design from this?</b></summary>

Be careful. Brand names, logos and some designs are protected by trademark, copyright, or design rights, and selling replacement parts for safety-critical systems carries liability. Original accessories you design yourself are generally safer. If in doubt, ask a qualified professional.

</details>

<details>
<summary><b>🔋 Can I work on electrified models using this?</b></summary>

The diagrams help you _understand_ them, but high-voltage systems need specialist training. Don't attempt repairs without it.

</details>

<details>
<summary><b>🧭 I can't find my model. Why?</b></summary>

Check the **model year** and **exact model code**. Names can be shared across years but parts differ. If it's genuinely missing, open an issue.

</details>

<details>
<summary><b>💻 Which operating systems work?</b></summary>

Browsing and the tools above work on **Windows, macOS and Linux**. The scraper needs Python 3 and Playwright.

</details>

---

## 🤝 Contributing

Contributions are very welcome! 🎉

- 🐞 **Report problems:** open an issue (broken file, wrong folder, missing model).
- 📝 **Improve docs:** typos, clearer guides, translations.
- 🧊 **Share your work:** original CAD models, printable accessories, measurement sheets, and fit notes for specific models.
- 💡 **Suggest improvements:** new tools, workflows, tutorials.

### 📏 Guidelines

1. Keep folder and file names **lowercase with underscores** (`a-z`, `0-9`, `_`).
2. Put your own designs in a clearly named folder, e.g. `community/<your_name>/<project>/`.
3. Include a **short README** with your project: model code, year, material, print settings, and a photo.
4. Mark anything **untested** as untested, and anything **safety-relevant** with a warning.
5. Only upload work you have the right to share.

---

## ⚖️ Legal & Disclaimer

- 🏷️ This is an **unofficial, independent** project. It is **not affiliated with, endorsed by, or sponsored by Kawasaki**.
- 📄 The [MIT License](LICENSE) is for this project's own code and text. It does not grant rights to Kawasaki's documents.
- ©️ Kawasaki names, logos, manuals and diagrams are the property of **their respective owners**. Documents in this repository are provided for **personal reference, education and repair information**. Check the owner's terms of use before redistributing or using them commercially.
- 🗑️ If you are a rights holder and want content removed, please open an issue or contact the maintainer and it will be handled promptly.
- 🛠️ **No warranty.** All information is provided "as is." Always verify against official documentation for your exact vehicle, and use qualified professionals for safety-critical work.
- 👤 You are responsible for how you use this information, including any parts you design, print or manufacture.

---

## 📘 Glossary

| Term                    | Meaning                                                                  |
| ----------------------- | ------------------------------------------------------------------------ |
| **Exploded view**       | Drawing showing parts separated along their assembly path                |
| **Callout**             | Number on a diagram linking a part to the parts list                     |
| **Model code**          | Kawasaki's identifier for an exact vehicle variant                       |
| **Model year**          | Year designation of the vehicle, which may differ from purchase year     |
| **STL**                 | Mesh file format for 3D printing                                         |
| **3MF**                 | Modern 3D printing format that keeps units and settings                  |
| **STEP (.step/.stp)**   | Universal, precise CAD exchange format                                   |
| **DXF**                 | 2D drawing exchange format for laser/waterjet/CAD                        |
| **SVG**                 | Scalable vector graphic, good for traced outlines                        |
| **FDM**                 | Printing by melting filament layer by layer                              |
| **Tolerance**           | Allowed variation in a dimension                                         |
| **Infill**              | Internal structure density of a 3D print                                 |
| **OCR**                 | Optical character recognition: turns images of text into searchable text |
| **Reverse engineering** | Recreating a part's design by measuring and analysing it                 |
| **DFM**                 | Design for manufacturing: designing so a part is easy to make            |

---

<div align="center">

### 💚 Thank you for visiting!

If this library helped you fix something, learn something, or build something, **give the repo a ⭐** and share it with a fellow rider or maker.

**Happy riding, wrenching, and making!** 🏍️🔧🖨️

_Let the good times roll._ 🤙

</div>
