# Filament Budget

Filament Budget turns an image into a face-down 3D print using up to nine filaments. It generates a color map for the selected filaments and uses it to plan artwork under an estimated swap limit.

## Download for Mac

[Download Filament Budget for Mac](https://github.com/Chosencode25/filament-budget/releases/latest/download/Filament-Budget-macos-arm64.dmg). Requires an Apple Silicon Mac (M1 or newer) with macOS 14 or later.

1. Open the downloaded `.dmg`.
2. Drag **Filament Budget** onto **Applications**.
3. Open **Filament Budget** from Applications.

The app includes Python and exports 3MF directly. If macOS blocks the first launch, go to **System Settings → Privacy & Security**, click **Open Anyway**, and confirm. [Apple’s first-launch instructions](https://support.apple.com/en-us/102445)

## Run from source

Install Python 3.11 or newer with Tk. From this folder, set up a virtual environment and launch the standalone edition.

```sh
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements.txt
python filament_budget_standalone.py
```

The standalone edition has **Export S1…** and **Export P3C…** buttons for the Anycubic Kobra S1 and Bambu Lab P3C profiles. Open the 3MF as a project to load its filament assignments, 0.12 mm first layer, and 0.08 mm regular layers. Check the filament mapping in your slicer before printing.

For other printers, use **File → Export from slicer template…** to select a saved slicer project, or **File → Export portable 3MF…** to use the active print settings in your slicer. From the standalone command line, pass `--project-template path/to/template.3mf` with `--output`.

For automatic swap verification, install OrcaSlicer and run `python filament_budget.py`. On macOS it checks the standard application location. Pass `--slicer` to use a different installation.

## Export a print

Use **File → Save Project** to bundle the original image and editable settings in a `.filamentbudget` file. **Open Project** rebuilds the preview from the saved settings. Use **Save Project As** for a separate copy.

Open **Print size & quality** to set the longest side from 40 to 200 mm. The other side follows the source image's proportions. At Standard quality, a 2:1 image set to 160 mm renders at 320 × 160 and prints at 160 × 80 mm. Draft uses about 0.625 mm per pixel and Fine about 0.40 mm. The main preview uses the planning grid. **View layers** and 3MF export use the selected export grid.

Open **Final Artwork** to adjust the predicted print. **Whole image** sets the global adjustments. Add a selection to paint or erase a local mask, adjust its sliders, and change its priority with **Move up** or **Move down**. **Show selection** displays the mask. Choose **Apply** to use the result in the layer viewer and exports. Editable projects keep the original image and save the adjustments and brush strokes separately.

In **Filaments & color map**, click **Non-shading mode** to set the active filaments to 0% show-through and allow multiple colors only on the face layer. Deeper layers each use one filament, and the swap limit still applies.

1. Open an image. Use **Import filament colors** to load a saved color set in the standalone edition, or start with the bundled set and edit its colors.
2. Open **Filaments & color map**, set **Number of colors**, and choose the slicer slots, colors, and show-through values. The planner may use fewer filaments to stay within the swap limit. Artwork layers default to four colors and backing layers to two. In **Layer settings**, select **Allowed colors** and set **Max colors** to **Unlimited** to let that layer use any allowed filament in the palette. Custom color maps are estimates. The bundled four-color set uses the original swatch calibration.
3. Set the maximum filament changes. In **Layer settings**, you can set 1–64 total layers, up to 16 artwork layers, a multicolor-layer limit, and filament rules for individual layers. Prints start with 13 layers by default. Use **Protect detail** to select light lettering on the face. The verified edition also offers **Trace a line**.
4. Open **View layers** to inspect each layer in build-plate orientation, with its height and filament coverage. Then select **Export 3MF**. The artwork faces the build plate and reads correctly after you flip the finished piece over.

In your slicer, use a 0.12 mm first layer, 0.08 mm regular layers, and 100% infill. Use a 0.42 mm first-layer line width with a 0.4 mm nozzle. The verified edition includes these settings in the selected printer profile. The bundled printer profile is for the Anycubic Kobra S1.

## Choose filaments automatically

1. Open an image and set the swap limit. In **Filaments & color map**, choose the number of colors and the slicer slots you want to fill.
2. Open **Auto-select…**. Add spools by name, RGB color and show-through percentage. **Add current filaments** copies the current set into the library. Library edits save immediately on this Mac in `~/Library/Application Support/Filament Budget/filaments.json`.
3. Click **Find matches**. The app uses the image histogram to shortlist sets, then compares their predicted prints under your layer rules and swap limit. A lower ΔE00 indicates a closer predicted color match. This is a bounded search, so other combinations may also work well.
4. Review the suggested sets and slot assignments. Click **Use match**, then **Use these filaments** to apply the selection. Load the corresponding spools into those slots when printing.

The library can hold more than nine spools. The active palette can use up to nine. Single-slot layer locks keep the assigned filament. A complete active calibration stays available when its four filaments are selected together. Mixed sets use estimated colors.

## Calibrate four filaments

1. In **Filaments & color map**, select four slots and set their approximate solid colors. Choose **Calibrate filaments…**. The lightest and darkest filaments need enough contrast for the corner markers.
2. Choose **Kobra S1** or **Bambu P3C** and save the card. Open the 3MF as a project, confirm slot assignments and print face down at 100% scale. The 110 × 80 mm card uses a 0.12 mm face and twelve 0.08 mm layers.
3. Photograph the smooth face on white paper in diffuse light. Keep the dark bar at the upper left and all four corner squares visible. Reopen calibration with the same four slots and colors, then choose **Open photo…**. If needed, click **Reset markers** and mark the four dark square centers clockwise from the top left.
4. Check the measured solids. **Save profile…** writes a reusable JSON file. Choose **Use calibration**, then **Use these filaments**. Saving the editable project also stores the calibration.

Open **Demo report** to try simulated measurements before printing. After importing a photo, open **Calibration report** to review the measured colors, uneven samples and RGB show-through. The **Artwork comparison** tab uses the open image with the same layer settings and swap limit for both previews.

The default stack uses 128 sampled combinations across two backings. Custom stacks use fitted red, green and blue show-through estimates. The displayed percentage is their average. The report tests the optical model by holding out 32 combinations at a time and fitting the other 96. Lower ΔE00 means closer agreement with the photo. Photo uniformity measures variation within patches. Camera settings and lighting can still affect all colors together.

## Tests

```sh
python -m unittest discover -s tests -v
```

## Build the Mac download

On an Apple Silicon Mac, create the same virtual environment described above using Python with Tk. Then run:

```sh
python -m pip install PyInstaller==6.22.3
bash scripts/build_macos.sh /absolute/path/to/Filament-Budget-macos-arm64.dmg
```
