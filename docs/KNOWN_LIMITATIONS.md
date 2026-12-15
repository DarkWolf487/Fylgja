# Known Limitations

- No GGUF model or llama.cpp executable was available during development.
- Actual model loading and inference are blocked until the Creator supplies a compatible
  local model/runtime.
- Execution is a constrained workspace, not a hardened sandbox.
- Tkinter drag-and-drop is not guaranteed; file-picker import is the implemented
  fallback.
- Android/Samsung packaging is blocked by missing SDK/NDK, build tools, and device.
- Vault passphrase protection does not protect against OS administrator/root access.
- The desktop archive is not a `.deb` or system installer. It is a versioned one-folder
  Linux archive.
- Local model executable compatibility is reported, not guaranteed for every GGUF
  model or llama.cpp variant.
