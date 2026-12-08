# Filament Budget

Filament Budget turns an image into a four-filament, face-down 3D print. It generates a color map for the selected filament slots and uses it to plan artwork under a maximum swap count. Before saving a 3MF, it runs OrcaSlicer and checks the actual filament-change count.

## Run the app

Install Python 3.11 or newer with Tk and install OrcaSlicer. From this folder, set up a virtual environment and launch the app.

```sh
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements.txt
python filament_budget.py
```

On macOS, the app checks the standard OrcaSlicer application location. To use a different installation, pass `--slicer` with the path to the executable.

## Export a print

1. Open an image and select a saved OrcaSlicer 3MF project for your printer. The bundled profile is for an Anycubic Kobra S1 with a 0.4 mm nozzle.
2. Open **Filaments & color map** to choose four slicer slots and set their colors and show-through values. Custom color maps are estimates. The bundled set uses the original swatch calibration.
3. Set the maximum filament changes. Use **Protect detail** to keep selected lines or lettering continuous on the face.
4. Select **Verify and export 3MF**. The artwork prints against the build plate and reads correctly after you flip the finished piece over.

The default face layer is 0.12 mm high. For 0.4 mm nozzles the exported profile specifies a 0.42 mm first-layer line width. When opening a 3MF in another slicer, check these values in the active process preset before slicing.

## Tests

```sh
python -m unittest discover -s tests -v
```
