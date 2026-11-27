param(
    [string]$ProjectId = "able-rarity-429416-q1",

    [string]$Region = "asia-southeast1",
    [string]$ServiceName = "repoatlas-backend"
)

$ErrorActionPreference = "Stop"

Write-Host "1. Enabling required Google Cloud APIs on '$ProjectId'..." -ForegroundColor Cyan
gcloud services enable `
    run.googleapis.com `
    cloudbuild.googleapis.com `
    artifactregistry.googleapis.com `
    firebase.googleapis.com `
    firebasehosting.googleapis.com `
    --project $ProjectId

Write-Host "2. Deploying Backend (FastAPI + Docker) to Cloud Run..." -ForegroundColor Cyan
gcloud run deploy $ServiceName `
    --source "./backend" `
    --project $ProjectId `
    --region $Region `
    --platform managed `
    --allow-unauthenticated `
    --set-env-vars="CORS_ORIGINS=https://repoatlas-ued.web.app,https://repoatlas-ued.firebaseapp.com" `
    --memory 1Gi `
    --cpu 1 `
    --concurrency 20 `
    --timeout 300

$ServiceUrl = (gcloud run services describe $ServiceName --project $ProjectId --region $Region --format "value(status.url)").Trim()
if (-not $ServiceUrl) {
    throw "Could not retrieve Cloud Run service URL."
}
Write-Host "   Cloud Run URL: $ServiceUrl" -ForegroundColor Green

Write-Host "3. Updating frontend/config.js with Cloud Run URL..." -ForegroundColor Cyan
@"
// RepoAtlas Frontend Runtime Configuration (auto-updated by deploy.ps1)
window.REPOATLAS_CONFIG = {
  apiBaseUrl: "$ServiceUrl",
  defaultTarget: "demo"
};
"@ | Set-Content -Path "./frontend/config.js" -Encoding UTF8

Write-Host "4. Deploying Frontend to Firebase Hosting..." -ForegroundColor Cyan
npx --yes firebase-tools deploy --only hosting --project $ProjectId

Write-Host "DONE! Frontend & Backend deployed." -ForegroundColor Green
