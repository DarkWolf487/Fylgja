# Known Limitations

- No real GGUF weights or `llama.cpp` executable were available. Real-model load and
  generation are not verified; automated inference tests use temporary fake CLI
  programs.
- Runtime CLI capability detection depends on the selected executable's `--help`
  output. A model may still fail at load/generation if the executable lacks required
  features or was built without the selected GPU backend.
- GPU discovery is currently limited to NVIDIA `nvidia-smi` and the AMD ROCm device
  node. GPU offloading has not been tested with a real device or model.
- Tk drag-and-drop requires the optional Tcl/Tk `tkdnd` package and was unavailable
  for testing; file-browser import is available.
- The package is a portable Linux one-folder archive, not a `.deb` or system
  installer. Its launch was tested after extraction into an isolated location.
- Upgrade behavior with populated user data was not exercised; user data is stored
  outside the app bundle, and archive extraction itself does not write those paths.
- Android/Samsung packaging and device testing are unavailable because the Android
  SDK/NDK/build tools and device are absent.
- Development execution is a constrained workspace, not a hardened hostile-code
  sandbox.
- Creator Vault passphrase protection does not protect against OS administrator/root
  access.
