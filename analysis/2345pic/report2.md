# 最新版2345看图王_KTW9.exe — reverse-engineering report

Artifact: `D:\Documents\REA\最新版2345看图王_KTW9.exe`
Size: 114,864,070 bytes
SHA-256: `8ab89cd1a43d092a86220925a030811251d00837e18e506ed8d3ff0cf3474584`
Analysis date: 2026-12-12
Method: static analysis only. The installer was never executed, and no extracted file was executed. All embedded payloads were carved and hash-verified offline.

## Verdict

The file is a **single-file Inno Setup 6.6.1 installer**, unsigned, with fully randomized internal identity (`AppName=ZF7A4V.exe`, random install path, random payload names). It installs **four embedded files** and then runs one of them plus opens a 2345 promo URL.

The installed program is a **protected CEF (Chromium Embedded Framework) x64 application** with a sidecar DLL that carries 208 randomly named exports. It also ships two disguise files with large high-entropy tails:

- a valid 800x600 PNG with **10,811,476 bytes of hidden data appended inside its IDAT stream**, and
- a 93,323,264-byte file named `2345pic-2.ico` that is not an icon but an unknown high-entropy blob (plausibly an encrypted bundled runtime, unconfirmed).

The inner executable carries a **valid PKCS#7 Authenticode signature from X.D. Network Inc. (Shanghai, 2345's corporate entity)** but the shipped bytes **do not match the signed digest**, and the PE security directory points into the middle of the signature blob, so Windows cannot validate it. That is a strong indicator of post-signing modification / repacking.

## Artifact identity

| Field | Value |
|---|---|
| File type | PE32, x86, GUI subsystem |
| Compile timestamp | 2025-11-19 13:11:24 UTC (`0x691DC1FC`) |
| Version resource | ProductVersion `37.11.0`, ProductName `ZF7A4V.exe`, Company empty, Description empty |
| Authenticode | Not signed |
| Overlay | 113,992,134 bytes (embedded Inno data + compressed setup program) |

## Packaging — Inno Setup 6.6.1 (verified)

Evidence:

- The setup loader offset table (PE resource type 10, name 11111, lang 1033, file offset `0xD3E94`) parses exactly per Inno's `TSetupLdrOffsetTable`, with a matching CRC32 (`0x34D8077C`):
  - ID `rDlPtS` + `CD E6 D7 7B 0B 2A`, revision **2**
  - `TotalSize=114,864,070`, `OffsetEXE=0x6C80C61`, `UncompressedSizeEXE=3,755,520`, `CRCEXE=0xBE729E1B`
  - `Offset0=0x6C7BAF2` (setup-0 headers), `Offset1=0xD4E00` (file data)
- At `Offset0` the 64-byte SetupID is `Inno Setup Setup Data (6.6.1)`, followed by a 49-byte encryption header (`EncryptionUse=none`, 220,000 KDF iterations, zero salt/nonce) and two LZMA1-compressed blocks.
- The decompressed primary header stream (45,802 bytes) contains the Inno `TSetupHeader` and tables; the second stream (356 bytes) contains the file-location entries.
- The loader stub imports only CRT/Delphi runtime functions and `comctl32/user32/oleaut32/advapi32`; **no networking APIs** (no WinINet/WinHTTP/ws2_32/urlmon). The outer installer cannot download anything by itself.
- The embedded `CompiledCodeText` is `IFPS` (Inno Pascal script), 1,753 bytes. Its symbol table contains only standard wizard code (`TSetupForm`, `TNewButton`, `TWizardForm`, `ShouldSkipPage`, `CurPageChanged`, `ScaleX/Y`, `NextButton.OnClick`, `FileExists`, `InitializeSetup`, `UninstallProgressForm`) and **no custom literals** (no URLs, commands or registry names). The `[Code]` section is UI boilerplate.

### Header fields (decompressed, exact)

| Field | Value |
|---|---|
| AppName | `ZF7A4V.exe` |
| AppId | `{{a75970f0-06f1-4418-880c-5b07eccd61d0}}` |
| AppVersion | `37.11.0` |
| AppVerName / Publisher / URLs / Copyright | empty |
| DefaultDirName | `C:\bstlog\hvvtz\Wggn` |
| DefaultGroupName | `(Default)` |
| UninstallFilesDir | `{app}` |
| CreateUninstallRegKey | `yes` |
| Uninstallable | `no` |
| CloseApplicationsFilter | `*.exe,*.dll,*.chm` |
| Language | 1: `default` / `English`, font `Segoe UI` |
| Custom messages | 12, all standard Inno messages |
| Entry counts | 4 files, 4 file locations, 2 Run entries; 0 dirs/icons/INI/registry/delete entries |

### Embedded files (verified against the installer's own SHA-256)

| # | Install path | Original size | Stored size | SHA-256 | Flags |
|---|---|---|---|---|---|
| 1 | `{app}\biG7\8.oL` | 6,868,992 | 5,963,367 | `410f6ce2a208814b4af80e919115a55e367969ab59d28a3a089db3696a10b134` | compressed, UTC timestamp, call-conv optimized |
| 2 | `{app}\biG7\EBt9rj.exe` | 3,702,600 | 2,720,405 | `de9f66eb46fc96c85e0407cdcf6f419099178ce99f7d316bc15b9a5b72602660` | compressed, UTC timestamp, call-conv optimized |
| 3 | `{app}\biG7\vj8fnvx1.72` | 10,868,024 | 10,868,053 | `7b17b644165b89e18a97943f15525508a62aeb32d93dc9fb4635e5652687920b` | compressed, UTC timestamp |
| 4 | `{app}\JUyL\2345pic-2.ico` | 93,323,264 | 93,329,041 | `4dcf5c7e609e657f754ad9e0b132d0d594901961a77c1bc5d3e757d3c60edf6f` | compressed, UTC timestamp |

Each file is stored in its own LZMA2 chunk (`zlb\x1a` magic) in the data region at `0xD4E00 + {0, 5,963,371, 8,683,780, 19,551,837}`. Files 1 and 2 additionally use Inno's x86 call-instruction filter, which had to be reversed (flip variant) to reproduce the recorded SHA-256. Extraction is therefore proven byte-exact against the installer's metadata, independent of any unpacker.

### Run entries

| # | Command | Notes |
|---|---|---|
| 1 | `{app}\biG7\EBt9rj.exe` | description `{cm:LaunchProgram,hvvtzWggn}` ("Launch hvvtzWggn") |
| 2 | `https://2345nb.com/a` | opened via shell; description `{cm:LaunchProgram,https://2345nb.com/a}` |

There are no services, scheduled tasks, registry entries, INI entries, or delete actions in the setup data. Installation writes the four files under the random directory `C:\bstlog\hvvtz\Wggn`, optionally registers an uninstall entry (`CreateUninstallRegKey=yes`, but `Uninstallable=no`), then launches the program and opens the URL.

## Payload analysis

### 1. `8.oL` — sidecar DLL (protected)

- PE32+ **x64**, 6,868,992 bytes, timestamp 2017-01-30 00:03:12 UTC.
- Sections: `.text .rdata .data .pdata ./_@ .rsrc .reloc` (the `./_@` name is non-standard).
- Imports: only `KERNEL32.dll!LocalAlloc`, `KERNEL32.dll!LocalFree`.
- Exports: 208 randomly named symbols, export directory describes 1,136 functions; `EBt9rj.exe` imports 108 of these names.
- File entropy 7.908; no readable strings or URLs in the extracted bytes (in-memory scanned).
- This is a code container tightly coupled to the main executable: the exe calls random-named functions implemented here. The empty import surface, random export names and anomalous section name indicate a custom/protected build (specific protector not identified; no known protector markers found).
- The filesystem copy of this file disappeared between the verified write and a later directory listing, consistent with local antivirus quarantine; all analysis of it was done in memory from the installer.

### 2. `EBt9rj.exe` — protected CEF application, vendor-signed but tampered

- PE32+ **x64**, GUI subsystem, 3,702,600 bytes, timestamp 2017-02-08 08:03:08 UTC.
- Sections are conventional (`.text .rdata .data .pdata .gfids .tls .rsrc .reloc`); no version resource; resource directory effectively empty.
- Direct imports: only from the sidecar `8.oL` (108 random names).
- **Delay imports: `libcef.dll`, 37 `cef_*` functions** (string/list/dictionary helpers, `cef_execute_process`, `cef_api_hash`, context/V8 helpers). The executable is a Chromium Embedded Framework client. This also means a `libcef.dll` runtime must exist wherever it runs; the installer does not ship one visibly.
- Overlay: 10,568-byte Authenticode PKCS#7 blob. The security directory entry says `(0x385C00, 0x2948)`, but the actual `WIN_CERTIFICATE` starts at `0x385600`; the directory points inside the blob and past EOF, so Windows treats the file as unsigned.
- The PKCS#7 itself is well-formed and the signature over the signed attributes verifies. Signer:
  - `CN=X.D. Network Inc., O=X.D. Network Inc., S=Shanghai, C=CN`
  - Issuer: `DigiCert Trusted G4 Code Signing RSA4096 SHA384 2021 CA1`
  - Certificate validity: 2025-05-16 to 2026-06-13 (expired at analysis time), thumbprint `16AE4FE4DDD6D340DBEAABAE36FCC244B20A2E59`
  - Timestamping chain references `DigiCert Trusted G4 TimeStamping RSA4096 SHA256 2025 CA1`.
- **The embedded image digest does not match the shipped bytes.** Embedded digest `4f586ad48d2ce3e0c38dceaa621d5630838f636e74b2a32527e2a91a1ab90c4d`; computed Authenticode SHA-256 over the shipped file with the signature excluded: `d27eeb78e980f8d3079b6c232051e4867979e6cc6dcbc18cb03ba13a4ed4922b`.
  - The hashing routine was validated on two known-good signed binaries on this host (`claude.exe` and `mullvad-daemon.exe`), both matching their embedded digests exactly.
  - Conclusion: the file **was modified after it was signed** (or the signature blob was attached to a different build). The signature is genuine-looking but invalid for these bytes.
- No plaintext 2345 branding or URLs are visible in the protected code.

### 3. `vj8fnvx1.72` — valid PNG with hidden appended payload

- Real PNG: IHDR 800x600, 8-bit, color type 2 (RGB); 1,322 IDAT chunks; all CRCs valid; the zlib stream decodes to exactly 1,440,600 bytes (the expected raw image size for 800x600 RGB + filter bytes).
- The reconstructed image is a synthetic geometric test picture with green text **"Img 150"** and **"Rabbit"** (a test/benchmark-style image), not the hidden data.
- After the zlib stream's end marker, **10,811,476 additional bytes** remain inside the IDAT payload (`zlib.decompressobj().unused_data`). This is a polyglot/steganographic container: the file is a valid PNG, but it carries a large high-entropy blob invisible to normal image viewers.
- Hidden blob: size 10,811,476, SHA-256 `2f2bced9d0df7ac13b11c48e5ebbdbebc7c60513b2ec52bfb4d0f343fa85d0d4`, entropy 8.0, head `04dd58f66dd054494bbeda7bd91de3b6...`, no known magic in the samples checked. Purpose and encoding unknown.

### 4. `2345pic-2.ico` — 93 MB unknown blob

- 93,323,264 bytes, entropy 7.997, first bytes `1d be 0f 19 69 4a 73 53 ...`.
- No MZ, PK, 7z, RAR, CAB, PNG, gzip, bzip2 or Inno/ZLB markers; no ASCII URLs in the first 2 MB.
- The name suggests an icon, but the content is not an icon. It is an encrypted or compressed container (or raw payload). Its size is in the range of a bundled Chromium/CEF runtime, which the CEF delay import makes plausible, but this is **unconfirmed**.

## Behavior summary

1. User runs the unsigned 114 MB installer.
2. Inno Setup 6.6.1 extracts four files into `C:\bstlog\hvvtz\Wggn\biG7\` and `...\JUyL\`, registers an uninstall entry (per header flags), then runs `{app}\biG7\EBt9rj.exe` and opens `https://2345nb.com/a`.
3. `EBt9rj.exe` loads the sidecar `8.oL` (108 randomized API imports) and delay-loads `libcef.dll`; it is a CEF application. It also carries an invalidated vendor signature.
4. The installed tree contains a valid PNG with a 10.8 MB hidden tail and a 93 MB high-entropy "icon".
5. Network activity is not present in the installer stub; any network use happens inside the launched application. The only explicit URL in the installer is the 2345nb.com landing page.

Risk assessment: the combination of an unsigned repack with randomized names, a vendor-signed but digest-mismatched executable, a sidecar DLL with random exports, and two disguised high-entropy payloads is not consistent with a clean official release. Treat it as an untrusted bundle. The exact role of the hidden PNG data and the 93 MB blob remains unknown; resolving them requires executing the protected program in a sandbox or unpacking the protector.

## IOCs / indicators

Files and hashes:

- Installer: `8ab89cd1a43d092a86220925a030811251d00837e18e506ed8d3ff0cf3474584`
- `8.oL`: `410f6ce2a208814b4af80e919115a55e367969ab59d28a3a089db3696a10b134`
- `EBt9rj.exe`: `de9f66eb46fc96c85e0407cdcf6f419099178ce99f7d316bc15b9a5b72602660`
- `vj8fnvx1.72`: `7b17b644165b89e18a97943f15525508a62aeb32d93dc9fb4635e5652687920b`
- hidden PNG payload: `2f2bced9d0df7ac13b11c48e5ebbdbebc7c60513b2ec52bfb4d0f343fa85d0d4`
- `2345pic-2.ico`: `4dcf5c7e609e657f754ad9e0b132d0d594901961a77c1bc5d3e757d3c60edf6f`

Host artifacts:

- Directory `C:\bstlog\hvvtz\Wggn\` with subdirectories `biG7` and `JUyL` (names are randomized per build; do not rely on the exact spelling)
- Installed files named `8.oL`, `EBt9rj.exe`, `vj8fnvx1.72`, `2345pic-2.ico`
- Inno AppId `{{a75970f0-06f1-4418-880c-5b07eccd61d0}}` (uninstall registration, if created)
- Run action: launch of `{app}\biG7\EBt9rj.exe`; browser open of `https://2345nb.com/a`

Signer metadata (not malicious by itself; identifies the entity whose signature was applied to the pre-modification build):

- `CN=X.D. Network Inc., O=X.D. Network Inc., S=Shanghai, C=CN`
- Certificate thumbprint `16AE4FE4DDD6D340DBEAABAE36FCC244B20A2E59`, validity 2025-05-16 .. 2026-06-13
- Issuer `DigiCert Trusted G4 Code Signing RSA4096 SHA384 2021 CA1`

## Verification log

| Check | Result |
|---|---|
| Outer PE and loader offset table | Parsed; CRC32 matches; revision 2; offsets consistent with file size |
| Setup-0 header decryption-inspect | Inno Setup 6.6.1 SetupID; `EncryptionUse=none`; 220,000 KDF iterations; two LZMA1 blocks decompress cleanly |
| Header tables | 1 language, 12 messages, 4 file entries, 4 file locations, 2 run entries |
| File extraction | LZMA2 chunks + Inno call-instruction filter; all four SHA-256 match the installer's own metadata |
| PNG | 1,322 IDAT chunks, all CRCs valid; zlib decodes to 1,440,600 bytes; 10,811,476 bytes unused after stream end |
| `EBt9rj.exe` signature | PKCS#7 valid; signer X.D. Network; embedded digest does not match computed digest; security directory points into the blob |
| Authenticode hasher validation | `claude.exe` and `mullvad-daemon.exe` both match their embedded digests with the same algorithm |
| Extraction side effects | Extracted `8.oL` disappeared from the temp directory after writing (consistent with local AV quarantine); no file was executed |
| Host execution | None. Installer and payloads were not run. |

## Unknowns and next steps

1. **What the 93 MB `2345pic-2.ico` blob is.** Encrypted/packed, no recognizable header. It may be a bundled runtime (CEF/libcef is implied by the delay import) or a second-stage payload. Confirming it requires either unpacking the protector or running the program in a sandbox and watching file/network activity.
2. **What the 10.8 MB PNG tail is.** Same limitation; hidden data starts with `04dd58f6...` and has no known magic.
3. **Who modified the signed executable.** The signature implies an original X.D. Network build; the digest mismatch proves later modification. Whether the modification is a repacker's or a distribution-channel injection cannot be decided from this sample alone.
4. **Whether an existing `libcef.dll` is expected on the target.** The installer does not ship one; a clean VM run would show whether the program loads a pre-installed CEF or fetches it from somewhere (the PUP behavior would then be observable).

Recommended safe procedure: analyze in a disposable Windows VM with host-only networking and Procmon/network capture; do not run on the analysis host. Monitor process creation, file writes outside the install directory, DNS/HTTP, and whether the hidden PNG tail or the 93 MB blob is read/decrypted by `EBt9rj.exe`.

## Appendix — Inno layout details

- Loader offset table resource: type 10, name 11111, lang 1033 at file offset `0xD3E94`; record: ID 12 bytes `72 44 6C 50 74 53 CD E6 D7 7B 0B 2A`, revision 2, TotalSize 114,864,070, OffsetEXE `0x6C80C61`, UncompressedSizeEXE 3,755,520, CRCEXE `0xBE729E1B`, Offset0 `0x6C7BAF2`, Offset1 `0xD4E00`, TableCRC `0x34D8077C` (validated).
- Setup-0 at `0x6C7BAF2`: SetupID (64 bytes) + encryption header CRC/49-byte header (all-zero material, `EncryptionUse=0`, KDF iterations 220,000) + block 1: CRC `0x855661DC`, stored 20,478, compressed, LZMA1 props `0x5D` (dict 2 MiB), decompressed 45,802 bytes; block 2: stored 234, same LZMA1 parameters, decompressed 356 bytes (file-location entries).
- File chunks at `0xD4E00` + `{0, 5963371, 8683780, 19551837}`; each starts with `zlb\x1a`; data sizes 5,963,367 / 2,720,405 / 10,868,053 / 93,329,041; StartOffset points at the 4-byte magic; each chunk occupies magic + `ChunkCompressedSize` bytes, and the 4-byte gaps explain the offset arithmetic.
