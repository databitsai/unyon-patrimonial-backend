# GCS Bucket Setup — `<BUCKET>`

Valores de este proyecto (ambiente único **dev**):

| Marcador | Valor |
|---|---|
| `<PROJECT_ID>` | `unyon-patrimonial-backend` |
| `<BUCKET>` | `unyon-patrimonial-cases-files-dev` |
| `<SA>` | `patrimonial-backend-sa@unyon-patrimonial-backend.iam.gserviceaccount.com` |
| `<REGION>` | `us-central1` (la misma que Cloud Run) |


Guía para dejar el bucket de archivos de casos listo para producción en el proyecto **`<PROJECT_ID>`**, región **`<REGION>`**.

- Acceso: **privado + Signed URLs**
- Features: Uniform bucket-level access, Public access prevention, Versioning, CMEK, Lifecycle, CORS
- Auth backend: **Workload Identity / ADC** (sin JSON keys)

---

## 1. Crear el bucket (Consola web)

1. Abrir **Cloud Storage → Buckets** en el proyecto `<PROJECT_ID>`:
   <https://console.cloud.google.com/storage/browser?project=<PROJECT_ID>>
2. Click **CREATE**.
3. **Name**: `<BUCKET>`.
4. **Location type**: `Region` → **`<REGION>`**.
5. **Storage class**: `Standard`.
6. **Access control**:
   - Marcar **Uniform** (uniform bucket-level access).
   - Marcar **Enforce public access prevention on this bucket**.
7. **Protection tools**:
   - **Object Versioning**: ON.
   - **Encryption**: **Customer-managed encryption key (CMEK)** — requiere la llave del paso 2 lista primero.
8. Click **CREATE**.

---

## 2. CMEK (Cloud KMS)

1. Ir a **Security → Key Management**:
   <https://console.cloud.google.com/security/kms?project=<PROJECT_ID>>
2. Habilitar la API **Cloud KMS** si lo pide.
3. **CREATE KEY RING**:
   - Name: `patrimonial-keyring`
   - Location: `<REGION>` (misma región que el bucket).
4. Dentro del keyring, **CREATE KEY**:
   - Name: `patrimonial-cases-files-key`
   - Purpose: **Symmetric encrypt/decrypt**
   - Rotation: `90 days`.
5. Otorgar rol **Cloud KMS CryptoKey Encrypter/Decrypter** al **service agent de GCS**:
   - Formato: `service-<PROJECT_NUMBER>@gs-project-accounts.iam.gserviceaccount.com`
   - La consola lo sugiere automáticamente al elegir CMEK en el bucket.
6. Regresar al bucket y seleccionar esta llave como CMEK.

> La llave KMS y el bucket deben estar en la misma región.

---

## 3. Lifecycle rules

Bucket → tab **Lifecycle** → **ADD A RULE**.

| # | Acción | Condición |
|---|---|---|
| 1 | Set storage class → `Nearline` | Age = 30 días |
| 2 | Set storage class → `Coldline` | Age = 180 días |
| 3 | Delete object | Number of newer versions ≥ 3 **AND** Days since becoming noncurrent ≥ 30 |
| 4 | Delete incomplete multipart uploads | Age = 7 días |

Ajustar según la política de retención legal para casos.

---

## 4. CORS (subida directa desde frontend)

CORS se aplica vía `gcloud` (no hay UI). Hay un solo ambiente (dev).

### `cors-dev.json`

```json
[
  {
    "origin": ["http://localhost:5173", "https://<FRONTEND_VERCEL_URL>"],
    "method": ["GET", "PUT", "POST", "HEAD"],
    "responseHeader": ["Content-Type", "x-goog-resumable", "Authorization"],
    "maxAgeSeconds": 3600
  }
]
```

### Aplicar

```powershell
gcloud storage buckets update gs://<BUCKET> --cors-file=cors-dev.json
```

### Inspeccionar / limpiar

```powershell
gcloud storage buckets describe gs://<BUCKET> --format="json(cors_config)"
gcloud storage buckets update   gs://<BUCKET> --clear-cors
```


---

## 5. IAM y Workload Identity

### A. Crear service account

**IAM & Admin → Service Accounts → CREATE**:
- Name: `patrimonial-backend-sa`
- Email: `<SA>`

### B. Roles mínimos sobre el bucket

En el bucket → tab **Permissions** → **GRANT ACCESS**:
- Principal: `<SA>`
- Rol: **`Storage Object Admin`** (lectura/escritura/borrado de objetos, no admin del bucket).

### C. Permitir firmar Signed URLs sin llave privada

En la página del propio service account → tab **PERMISSIONS** → **GRANT ACCESS**:
- Principal: la **misma SA** (`<SA>`)
- Rol: **`Service Account Token Creator`**

Esto habilita firmar Signed URLs vía IAM `signBlob` usando ADC.

### D. Vincular a runtime

**Cloud Run**: al deployar, en "Security" seleccionar `patrimonial-backend-sa` como identidad. ADC funciona automáticamente.

**GKE con Workload Identity**:

```powershell
gcloud iam service-accounts add-iam-policy-binding <SA> `
  --role="roles/iam.workloadIdentityUser" `
  --member="serviceAccount:<PROJECT_ID>.svc.id.goog[NAMESPACE/KSA_NAME]"
```

Y anotar el KSA con:
```yaml
iam.gke.io/gcp-service-account: <SA>
```

**Dev local**:
```powershell
gcloud auth application-default login
```
No usar JSON keys.

---

## 6. Wiring en el backend

### `requirements.txt`

```
google-cloud-storage==2.18.2
```

### Variables (Cloud Run / `.env` local)

```dotenv
APP_GCP_PROJECT_ID=<PROJECT_ID>
APP_GCS_BUCKET_CASES_FILES=<BUCKET>
APP_GCS_SIGNER_SERVICE_ACCOUNT=<SA>
APP_GCS_SIGNED_URL_TTL_SECONDS=900
```

---

## 7. Verificación

```powershell
gcloud storage ls gs://<BUCKET>
gcloud storage buckets describe gs://<BUCKET> `
  --format="yaml(name,location,iamConfiguration,versioning,encryption,lifecycle,cors_config)"
```

Debe mostrar:

- `iamConfiguration.uniformBucketLevelAccess.enabled: true`
- `iamConfiguration.publicAccessPrevention: enforced`
- `versioning.enabled: true`
- `encryption.defaultKmsKeyName: projects/<PROJECT_ID>/locations/<REGION>/keyRings/patrimonial-keyring/cryptoKeys/patrimonial-cases-files-key`
- `lifecycle.rule: [...]`
- `cors_config: [...]`

---

## Notas / gotchas

- **CMEK + region**: la llave KMS y el bucket **deben estar en la misma región**.
- **Public access prevention** bloquea `allUsers` / `allAuthenticatedUsers`. Todo acceso será vía Signed URLs.
- **Signed URLs con ADC**: pasar `service_account_email=` en `blob.generate_signed_url(...)`. Requiere `roles/iam.serviceAccountTokenCreator` sobre la misma SA.
- **Nombres únicos globales**: si el nombre está tomado, agregar un sufijo (p. ej. `unyon-patrimonial-cases-files-dev-01`).
