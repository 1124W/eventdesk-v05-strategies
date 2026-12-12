[CmdletBinding()]
param(
    [Parameter(Mandatory=$true)][string]$Apk,
    [Parameter(Mandatory=$true)][string]$Output
)
$ErrorActionPreference = 'Stop'
$signDir = Join-Path $env:LOCALAPPDATA 'ArcPaper\release-signing'
$keyFile = Join-Path $signDir 'arc-paper-release.p12'
$secretFile = Join-Path $signDir 'password.dpapi'
$aliasName = 'arc-paper-release'
$sdk = if ($env:ANDROID_HOME) { $env:ANDROID_HOME } else { Join-Path $env:LOCALAPPDATA 'Android\Sdk' }
$bt = Get-ChildItem -LiteralPath (Join-Path $sdk 'build-tools') -Directory | Where-Object {
    (Test-Path -LiteralPath (Join-Path $_.FullName 'apksigner.bat')) -and $_.Name -match '^\d+\.\d+\.\d+$'
} | Sort-Object { [version]$_.Name } -Descending | Select-Object -First 1
if (-not $bt) { throw 'Android SDK Build Tools not found' }
$sourceApk = (Resolve-Path -LiteralPath $Apk).Path
$outApk = [IO.Path]::GetFullPath($Output)
if ($sourceApk -eq $outApk) { throw 'Select a separate output path' }
$null = New-Item -Path $signDir -ItemType Directory -Force
$null = New-Item -Path ([IO.Path]::GetDirectoryName($outApk)) -ItemType Directory -Force
if (-not (Test-Path -LiteralPath $secretFile)) {
    if (Test-Path -LiteralPath $keyFile) { throw 'Existing signing key has no DPAPI password file' }
    $raw = New-Object byte[] 32
    $rng = [Security.Cryptography.RandomNumberGenerator]::Create()
    try { $rng.GetBytes($raw) } finally { $rng.Dispose() }
    $secret = ConvertTo-SecureString ([Convert]::ToBase64String($raw)) -AsPlainText -Force
    [IO.File]::WriteAllText($secretFile, (ConvertFrom-SecureString $secret))
}
$secure = ConvertTo-SecureString ([IO.File]::ReadAllText($secretFile))
$bstr = [Runtime.InteropServices.Marshal]::SecureStringToBSTR($secure)
$scratch = Join-Path ([IO.Path]::GetTempPath()) ("arcpaper-" + [guid]::NewGuid() + ".apk")
try {
    $env:ARC_RELEASE_STOREPASS = [Runtime.InteropServices.Marshal]::PtrToStringBSTR($bstr)
    if (-not (Test-Path -LiteralPath $keyFile)) {
        & keytool -genkeypair -alias $aliasName -keystore $keyFile -storetype PKCS12 -keyalg RSA -keysize 3072 -validity 10000 -dname "CN=Arc Paper Release" -storepass:env ARC_RELEASE_STOREPASS -keypass:env ARC_RELEASE_STOREPASS
        if ($LASTEXITCODE -ne 0) { throw 'keytool failed' }
    }
    & (Join-Path $bt.FullName 'zipalign.exe') -p -f 4 $sourceApk $scratch
    if ($LASTEXITCODE -ne 0) { throw 'zipalign failed' }
    $sign = Join-Path $bt.FullName 'apksigner.bat'
    & $sign sign --ks $keyFile --ks-key-alias $aliasName --ks-pass env:ARC_RELEASE_STOREPASS --key-pass env:ARC_RELEASE_STOREPASS --v4-signing-enabled false --out $outApk $scratch
    if ($LASTEXITCODE -ne 0) { throw 'APK signing failed' }
    & $sign verify --verbose --print-certs $outApk
    if ($LASTEXITCODE -ne 0) { throw 'APK signature verification failed' }
} finally {
    [Runtime.InteropServices.Marshal]::ZeroFreeBSTR($bstr)
    Remove-Item Env:\ARC_RELEASE_STOREPASS -ErrorAction SilentlyContinue
    if (Test-Path -LiteralPath $scratch) { Remove-Item -LiteralPath $scratch }
}
