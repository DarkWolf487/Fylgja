# Android and Samsung Feasibility

## Status

BLOCKED: the environment has Java but no Android SDK/NDK, Gradle, ADB, Android build
UI framework, or connected Android device.

## Reusable

- core chat/memory services
- SQLite schema and migrations
- model registry metadata
- Creator Vault authorization and integrity policy
- audit/event model
- governance and patch records
- configuration abstractions

## Android adapters

Required adapters:

- native/third-party UI
- Android SAF/Storage Access Framework file picker
- Android lifecycle and permissions
- app-private or scoped-storage Vault location
- native llama.cpp-compatible JNI/NDK model adapter
- Android process and code-execution restrictions

## Vault and SQLite

Use an app-private directory or scoped storage for SQLite and Vault files. Android
full-disk encryption and app sandboxing are stronger than desktop DAC, but the app
must still lock sensitive editing in memory and document OS identity access
limitations.

## Inference

GGUF must remain a registry-referenced file or deliberate app import. Large model
memory/storage limits vary by device. A platform-native adapter is required; the
desktop subprocess adapter cannot be used unchanged.

## Development execution

Arbitrary generated-code execution is not practical or safe on Android. Android MVP
support should be limited to inspection and approved patch workflows or a hardened
platform-provided execution facility.

## Required next step

Install Android SDK/NDK and a build toolchain, choose a supported Android UI/build
framework, and add an Android device or emulator before attempting an APK build.
