# Portable Distribution & Code Signing (Azure Artifact Signing)

## Portable Build

Every release builds **both** deliverables from the same verified PyInstaller bundle:

- `dist/portable/acies-scheduler-portable.zip` — extract anywhere and run `ACIES Scheduler.exe` (no installer or admin rights required)
- `dist/setup/acies-scheduler-setup.exe` — Inno Setup installer with Start Menu / Desktop shortcuts and automatic Edge WebView2 bootstrapper

To build only the portable zip locally (no Inno Setup required):

```powershell
.\build-config\build.ps1 -PortableOnly
```

### Portable Data Storage (`portable.flag`)

- **Default:** User data is stored in `%USERPROFILE%\Documents\ProjectManagementApp`, so unzipping a newer release preserves all existing projects, notes, timesheets, and settings.
- **Self-contained / USB-stick mode:** Create an empty file named `portable.flag` next to `ACIES Scheduler.exe` (or set `ACIES_PORTABLE=1`). All app data (including `acies_project.db`) will then be stored inside a `data\` folder beside the executable.

---

## Eliminating Windows SmartScreen & Browser Warnings

`.github/workflows/release.yml` is pre-wired for **Microsoft Azure Artifact Signing** (formerly Azure Trusted Signing) using passwordless GitHub OIDC authentication.

When configured, the release pipeline signs **all** ACIES-authored binaries (`ACIES Scheduler.exe`, `acies-pdf-tools.exe`, and bundled ACIES AutoCAD worker DLLs) **before** creating `acies-scheduler-portable.zip` and `acies-scheduler-setup.exe`, then signs `acies-scheduler-setup.exe` and verifies every Authenticode signature and RFC 3161 timestamp.

Until the secrets/variables below are configured, releases still succeed and emit a warning noting that binaries are unsigned.

### One-Time Azure Setup

1. **Create an Artifact Signing account** in the Azure Portal (region such as `East US`, `West US 2`, or `West Europe`).
2. **Complete Identity Validation** for your organization (e.g., ACIES Engineering) or individual publisher profile.
3. **Create a Public Trust Certificate Profile** inside that Artifact Signing account.
4. **Create a Microsoft Entra ID App Registration** for GitHub Actions OIDC:
   - Under **Certificates & secrets → Federated credentials**, add a federated credential for your GitHub repository (e.g., matching tag pushes or the `main` branch / environment you release from).
   - Assign the **Artifact Signing Certificate Profile Signer** role to that app registration on the Artifact Signing account (or certificate profile).

### GitHub Repository Configuration

Add the following under **Repository Settings → Secrets and variables → Actions**:

#### Secrets
| Name | Value |
| --- | --- |
| `AZURE_CLIENT_ID` | Application (client) ID of the Entra ID App Registration |
| `AZURE_TENANT_ID` | Directory (tenant) ID of your Entra ID tenant |
| `AZURE_SUBSCRIPTION_ID` | Azure Subscription ID hosting the Artifact Signing account |

#### Variables
| Name | Example Value |
| --- | --- |
| `AZURE_SIGNING_ENDPOINT` | `https://eus.codesigning.azure.net/` (match your Artifact Signing account region) |
| `AZURE_SIGNING_ACCOUNT_NAME` | Your Artifact Signing account name |
| `AZURE_SIGNING_CERT_PROFILE_NAME` | Your Public Trust certificate profile name |

Once all 6 values are present, the next tagged release (`v*`) will automatically authenticate via OIDC, sign all binaries and the installer with SHA-256 + Microsoft RFC 3161 timestamping, verify the signatures, and publish both signed assets.
