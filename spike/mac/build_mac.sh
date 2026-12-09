#!/usr/bin/env bash
# Build the standalone macOS RescueBox (spike): spike/mac/dist/RescueBox.app and RescueBox-spike.dmg.
# Apple Silicon only, unsigned (internal use: first launch needs right-click → Open).
#
# Needs: the rescuebox Python env with pyinstaller, pywebview and pgserver installed, and the ONNX models
# present in the plugin folders (they are gitignored; the app bundles them).
set -euo pipefail
cd "$(dirname "$0")/../.."
source spike/env.sh

for m in src/image-similarity/image_similarity/onnx_models/siglip2-so400m-patch14-384.onnx \
         src/image-embeddings/image_embeddings/onnx_models/vision.onnx \
         src/face-detection-recognition/face_detection_recognition/onnx_models/facenet512_model.onnx; do
  [ -f "$m" ] || { echo "Missing model $m: install the plugin models first." >&2; exit 1; }
done
"$RB_PY" -c "import PyInstaller, webview, pgserver" || {
  echo "Install the build tools: $RB_PY -m pip install pyinstaller 'pywebview>=5,<7' pgserver==0.1.4" >&2; exit 1; }

OUT=spike/mac
"$RB_PY" -m PyInstaller --noconfirm --clean --distpath "$OUT/dist" --workpath "$OUT/build" "$OUT/RescueBox.spec"

DMG="$OUT/dist/RescueBox-spike.dmg"
STAGE="$OUT/build/dmg"
rm -rf "$STAGE" "$DMG"
mkdir -p "$STAGE"
ditto "$OUT/dist/RescueBox.app" "$STAGE/RescueBox.app"
ln -s /Applications "$STAGE/Applications"
hdiutil create -volname "RescueBox" -srcfolder "$STAGE" -fs APFS -format ULFO "$DMG"
rm -rf "$STAGE"
du -sh "$OUT/dist/RescueBox.app" "$DMG"
