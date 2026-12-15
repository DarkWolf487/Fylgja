# Local Models

The v0.1 registry supports GGUF files and a llama.cpp-compatible executable adapter.
No model is downloaded or copied automatically.

Registration:

1. Select a `.gguf` file.
2. Fylgja calculates SHA-256 and records the original file location.
3. Compatibility is reported based on executable/model availability.

For loading and generation, configure `llama_executable` in `config.json` or put
`llama-cli` on `PATH`.

The initial adapter invokes `llama-cli` with `-m`, `-p`, `-n`, and `--simple-io`
arguments. It does not use `llama-server` as a one-shot inference executable.
A compatible `llama-cli` binary is required to test actual generation.

No GGUF model or llama.cpp executable was available in the M0 environment, so model
generation is explicitly NOT TESTED.
