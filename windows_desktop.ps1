# Claude Bridge desktop helper for a remote Windows host. Windows PowerShell 5.1.
#
#   -Mode setup   register the on-demand task that runs the agent in the signed-in desktop
#   -Mode probe   report whether the helper and a signed-in desktop are available
#   -Mode relay   SSH side: one JSON request per input line, one JSON answer per output line
#   -Mode agent   desktop side: capture the primary screen and apply checked input
#
# An SSH session cannot see or control the desktop, so the relay passes each request
# to the agent through a named pipe that only this Windows user may open. Nothing
# listens on the network, and the agent exits when no viewer is left.
param([string]$Mode = '')

Set-StrictMode -Version 2
$ErrorActionPreference = 'Stop'

$script:HelperVersion = '1.0.0'
$script:Root = Join-Path $env:LOCALAPPDATA 'ClaudeBridge'
$script:TaskName = 'ClaudeBridgeDesktop'
$script:ViewerTtl = 30
$script:FrameTtl = 45
$script:MaxEdge = 1600
$script:MaxJpeg = 1000000
$script:SessionId = [guid]::NewGuid().ToString('N')
$script:Viewers = @{}
$script:Grants = @{}
$script:LastInput = 0.0
$script:Keys = @{
    'Return' = @(0x0D); 'Enter' = @(0x0D); 'Tab' = @(0x09); 'BackSpace' = @(0x08); 'Delete' = @(0x2E); 'Escape' = @(0x1B)
    'Left' = @(0x25); 'Up' = @(0x26); 'Right' = @(0x27); 'Down' = @(0x28); 'Home' = @(0x24); 'End' = @(0x23)
    'Prior' = @(0x21); 'Page_Up' = @(0x21); 'Next' = @(0x22); 'Page_Down' = @(0x22)
    'Shift_L+Tab' = @(0x10, 0x09); 'Alt_L+Tab' = @(0x12, 0x09); 'Super_L' = @(0x5B)
    'Control_L+Shift_L+z' = @(0x11, 0x10, 0x5A)
    'Control_L+a' = @(0x11, 0x41); 'Control_L+c' = @(0x11, 0x43); 'Control_L+v' = @(0x11, 0x56); 'Control_L+x' = @(0x11, 0x58)
    'Control_L+z' = @(0x11, 0x5A); 'Control_L+y' = @(0x11, 0x59); 'Control_L+s' = @(0x11, 0x53)
}
# Navigation keys and the Windows key need the extended-key flag.
$script:ExtendedKeys = @(0x2E, 0x25, 0x26, 0x27, 0x28, 0x24, 0x23, 0x21, 0x22, 0x5B)

# --- Shared helpers ---------------------------------------------------------------

function Get-Now { return [double]([DateTimeOffset]::UtcNow.ToUnixTimeMilliseconds()) / 1000 }

function Get-Field($object, [string]$name) {
    if ($null -ne $object) {
        $property = $object.PSObject.Properties[$name]
        if ($null -ne $property) { return $property.Value }
    }
    return $null
}

function ConvertTo-AsciiJson($value) {
    # ASCII only, so the console code page of the SSH session can never damage an answer.
    $json = $value | ConvertTo-Json -Compress -Depth 6
    return [regex]::Replace($json, '[^\x00-\x7f]', { param($match) '\u{0:x4}' -f [int][char]$match.Value })
}

function Test-Id($value, [int]$length) {
    return ($value -is [string]) -and ($value -cmatch ('^[0-9a-f]{' + $length + '}$'))
}

function Assert-Id($value, [int]$length = 32) {
    if (-not (Test-Id $value $length)) { throw '桌面操作标记无效。' }
    return $value
}

function Get-PipeName {
    return 'claude-bridge-desktop-' + [Security.Principal.WindowsIdentity]::GetCurrent().User.Value
}

function Get-ReceiptFolder {
    $folder = Join-Path $script:Root 'desktop-inputs'
    if (-not (Test-Path -LiteralPath $folder)) { [void](New-Item -ItemType Directory -Force -Path $folder) }
    return $folder
}

function Read-Receipt([string]$requestId) {
    $path = Join-Path (Get-ReceiptFolder) ((Assert-Id $requestId) + '.json')
    if (-not (Test-Path -LiteralPath $path)) { return $null }
    try {
        $record = [IO.File]::ReadAllText($path, [Text.Encoding]::UTF8) | ConvertFrom-Json
    } catch {
        throw '桌面输入回执不可读，请核对 Windows 画面，不会重试。'
    }
    $state = Get-Field $record 'state'
    if ((Get-Field $record 'request_id') -ne $requestId -or @('pending', 'applied', 'not_applied', 'unknown') -notcontains $state) {
        throw '桌面输入回执无效，不会重试。'
    }
    return $record
}

function Write-Receipt($record) {
    $folder = Get-ReceiptFolder
    $path = Join-Path $folder ($record.request_id + '.json')
    $temporary = Join-Path $folder ('input-' + [guid]::NewGuid().ToString('N') + '.tmp')
    [IO.File]::WriteAllText($temporary, (ConvertTo-AsciiJson $record), (New-Object Text.UTF8Encoding $false))
    if (Test-Path -LiteralPath $path) { [IO.File]::Delete($path) }
    [IO.File]::Move($temporary, $path)
}

function Get-ReceiptStatus([string]$viewer, [string]$requestId, [string]$fingerprint) {
    [void](Assert-Id $viewer); [void](Assert-Id $requestId); [void](Assert-Id $fingerprint 64)
    $record = Read-Receipt $requestId
    if ($null -eq $record -or (Get-Field $record 'viewer_id') -ne $viewer -or (Get-Field $record 'fingerprint') -cne $fingerprint) {
        return @{ request_id = $requestId; fingerprint = $fingerprint; state = 'unknown'; found = $false
                  matched = $false; completed = $false; refresh_required = $true }
    }
    $state = Get-Field $record 'state'
    if ($state -eq 'pending') { $state = 'unknown' }
    $status = @{ request_id = $requestId; fingerprint = $fingerprint; state = $state; found = $true; matched = $true
                 completed = (@('applied', 'not_applied') -contains $state); refresh_required = $true }
    $reason = Get-Field $record 'reason'
    if ($reason) { $status.reason = [string]$reason }
    return $status
}

function Test-Event($gesture) {
    # The same small vocabulary as the Ubuntu helper: no command, file name or free key.
    $kind = Get-Field $gesture 'kind'
    $fields = @{ click = @('button', 'clicks', 'kind', 'x', 'y'); scroll = @('delta_x', 'delta_y', 'kind', 'x', 'y')
                 drag = @('button', 'kind', 'to_x', 'to_y', 'x', 'y'); text = @('kind', 'text'); key = @('key', 'kind') }
    if (-not ($kind -is [string]) -or -not $fields.ContainsKey($kind)) { throw '桌面输入类型或字段无效。' }
    $names = @($gesture.PSObject.Properties | ForEach-Object { $_.Name } | Sort-Object)
    if (($names -join ',') -cne (($fields[$kind] | Sort-Object) -join ',')) { throw '桌面输入类型或字段无效。' }
    $unit = { param($value)
        if ($value -is [bool] -or -not ($value -is [ValueType]) -or [double]$value -lt 0 -or [double]$value -gt 1) { throw '桌面坐标或滚动范围无效。' } }
    if (@('click', 'scroll', 'drag') -contains $kind) { & $unit $gesture.x; & $unit $gesture.y }
    if ($kind -eq 'click') {
        if (@(1, 2, 3) -notcontains $gesture.button -or @(1, 2) -notcontains $gesture.clicks) { throw '鼠标按键或点击次数无效。' }
    } elseif ($kind -eq 'scroll') {
        foreach ($delta in @($gesture.delta_x, $gesture.delta_y)) {
            if ($delta -is [bool] -or -not ($delta -is [ValueType]) -or [Math]::Abs([double]$delta) -gt 1200) { throw '桌面坐标或滚动范围无效。' }
        }
        if ([double]$gesture.delta_x -eq 0 -and [double]$gesture.delta_y -eq 0) { throw '滚动距离不能为空。' }
    } elseif ($kind -eq 'drag') {
        & $unit $gesture.to_x; & $unit $gesture.to_y
        if ($gesture.button -ne 1) { throw '拖动仅支持鼠标左键。' }
    } elseif ($kind -eq 'key') {
        if (-not ($gesture.key -is [string]) -or -not $script:Keys.ContainsKey($gesture.key)) { throw '此快捷键不在桌面操作列表中。' }
    } else {
        $text = $gesture.text
        if (-not ($text -is [string]) -or $text.Length -lt 1 -or $text.Length -gt 20000 -or $text -match '[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]') {
            throw '桌面输入文字须为 1–20000 字，且不能含控制字符。'
        }
    }
}

# --- Desktop side: screen and input (replaced by fakes in the logic checks) ---------

function Initialize-Desktop {
    Add-Type -AssemblyName System.Windows.Forms
    Add-Type -AssemblyName System.Drawing
    Add-Type -TypeDefinition @'
using System;
using System.Runtime.InteropServices;
using System.Text;
namespace ClaudeBridge {
    public static class Native {
        [StructLayout(LayoutKind.Sequential)] struct MOUSEINPUT { public int dx; public int dy; public uint mouseData; public uint dwFlags; public uint time; public IntPtr dwExtraInfo; }
        [StructLayout(LayoutKind.Sequential)] struct KEYBDINPUT { public ushort wVk; public ushort wScan; public uint dwFlags; public uint time; public IntPtr dwExtraInfo; }
        [StructLayout(LayoutKind.Explicit)] struct INPUTUNION { [FieldOffset(0)] public MOUSEINPUT mi; [FieldOffset(0)] public KEYBDINPUT ki; }
        [StructLayout(LayoutKind.Sequential)] struct INPUT { public uint type; public INPUTUNION u; }
        [DllImport("user32.dll", SetLastError = true)] static extern uint SendInput(uint count, INPUT[] inputs, int size);
        [DllImport("user32.dll")] public static extern bool SetProcessDPIAware();
        [DllImport("user32.dll", SetLastError = true)] static extern IntPtr OpenInputDesktop(uint flags, bool inherit, uint access);
        [DllImport("user32.dll", SetLastError = true)] static extern bool CloseDesktop(IntPtr desktop);
        [DllImport("user32.dll", SetLastError = true, CharSet = CharSet.Unicode)] static extern bool GetUserObjectInformation(IntPtr handle, int index, StringBuilder info, int length, out int needed);

        public static void Mouse(int x, int y, uint flags, int data) {
            INPUT[] inputs = new INPUT[1];
            inputs[0].type = 0;
            inputs[0].u.mi.dx = x; inputs[0].u.mi.dy = y; inputs[0].u.mi.dwFlags = flags; inputs[0].u.mi.mouseData = unchecked((uint)data);
            if (SendInput(1, inputs, Marshal.SizeOf(typeof(INPUT))) != 1) throw new InvalidOperationException("SendInput");
        }
        public static void Key(ushort key, bool down, bool extended) {
            INPUT[] inputs = new INPUT[1];
            inputs[0].type = 1;
            inputs[0].u.ki.wVk = key; inputs[0].u.ki.dwFlags = (down ? 0u : 2u) | (extended ? 1u : 0u);
            if (SendInput(1, inputs, Marshal.SizeOf(typeof(INPUT))) != 1) throw new InvalidOperationException("SendInput");
        }
        // "Default" while the user's own desktop receives input; empty on the lock or consent screen.
        public static string InputDesktop() {
            IntPtr desktop = OpenInputDesktop(0, false, 0x0001);
            if (desktop == IntPtr.Zero) return "";
            try {
                StringBuilder name = new StringBuilder(256); int needed;
                return GetUserObjectInformation(desktop, 2, name, name.Capacity * 2, out needed) ? name.ToString() : "";
            } finally { CloseDesktop(desktop); }
        }
    }
}
'@
    # Physical pixels everywhere: the picture, the size and the pointer position must agree.
    [void][ClaudeBridge.Native]::SetProcessDPIAware()
}

function Test-DesktopUnlocked { return [ClaudeBridge.Native]::InputDesktop() -eq 'Default' }

function Get-DesktopGeometry {
    $bounds = [Windows.Forms.Screen]::PrimaryScreen.Bounds
    return @{ X = $bounds.X; Y = $bounds.Y; Width = $bounds.Width; Height = $bounds.Height }
}

function Get-ScreenFrame {
    $geometry = Get-DesktopGeometry
    $bitmap = New-Object Drawing.Bitmap $geometry.Width, $geometry.Height
    try {
        $graphics = [Drawing.Graphics]::FromImage($bitmap)
        try {
            $graphics.CopyFromScreen($geometry.X, $geometry.Y, 0, 0, (New-Object Drawing.Size $geometry.Width, $geometry.Height))
            $pointer = [Windows.Forms.Cursor]::Position
            [Windows.Forms.Cursors]::Arrow.Draw($graphics, (New-Object Drawing.Rectangle ($pointer.X - $geometry.X), ($pointer.Y - $geometry.Y), 32, 32))
        } finally { $graphics.Dispose() }
        $scale = [Math]::Min(1.0, $script:MaxEdge / [Math]::Max($geometry.Width, $geometry.Height))
        $width = [Math]::Max(2, [int][Math]::Floor($geometry.Width * $scale))
        $height = [Math]::Max(2, [int][Math]::Floor($geometry.Height * $scale))
        if ($scale -lt 1) {
            $scaled = New-Object Drawing.Bitmap $width, $height
            $graphics = [Drawing.Graphics]::FromImage($scaled)
            try {
                $graphics.InterpolationMode = [Drawing.Drawing2D.InterpolationMode]::HighQualityBilinear
                $graphics.DrawImage($bitmap, 0, 0, $width, $height)
            } finally { $graphics.Dispose() }
            $bitmap.Dispose()
            $bitmap = $scaled
        }
        $codec = [Drawing.Imaging.ImageCodecInfo]::GetImageEncoders() | Where-Object { $_.MimeType -eq 'image/jpeg' } | Select-Object -First 1
        $bytes = $null
        foreach ($quality in @(70, 50, 30)) {
            $parameters = New-Object Drawing.Imaging.EncoderParameters 1
            $parameters.Param[0] = New-Object Drawing.Imaging.EncoderParameter ([Drawing.Imaging.Encoder]::Quality, [long]$quality)
            $stream = New-Object IO.MemoryStream
            try { $bitmap.Save($stream, $codec, $parameters); $bytes = $stream.ToArray() } finally { $stream.Dispose() }
            if ($bytes.Length -le $script:MaxJpeg) { break }
        }
        return @{ Bytes = $bytes; Width = $width; Height = $height }
    } finally { $bitmap.Dispose() }
}

function Move-Pointer([double]$x, [double]$y) {
    # Absolute pointer units cover the primary screen from 0 to 65535.
    [ClaudeBridge.Native]::Mouse([int][Math]::Round($x * 65535), [int][Math]::Round($y * 65535), 0x8001, 0)
}

function Send-Button([int]$button, [bool]$down) {
    $flags = @{ 1 = @(0x0002, 0x0004); 2 = @(0x0020, 0x0040); 3 = @(0x0008, 0x0010) }[$button]
    $flag = $flags[1]
    if ($down) { $flag = $flags[0] }
    [ClaudeBridge.Native]::Mouse(0, 0, $flag, 0)
}

function Send-Key([string]$name) {
    $pressed = New-Object Collections.ArrayList
    try {
        foreach ($key in $script:Keys[$name]) {
            [void]$pressed.Add($key)
            [ClaudeBridge.Native]::Key($key, $true, ($script:ExtendedKeys -contains $key))
        }
    } finally {
        for ($index = $pressed.Count - 1; $index -ge 0; $index--) {
            [ClaudeBridge.Native]::Key($pressed[$index], $false, ($script:ExtendedKeys -contains $pressed[$index]))
        }
    }
}

function Send-Text([string]$text) {
    # Paste through the clipboard and put the user's own text back afterwards. A
    # clipboard holding something that cannot be put back (an image, files) is left alone.
    $value = $text -replace "`r?`n", "`r`n"
    $hadText = [Windows.Forms.Clipboard]::ContainsText()
    $data = [Windows.Forms.Clipboard]::GetDataObject()
    if (-not $hadText -and $null -ne $data -and @($data.GetFormats()).Count -gt 0) {
        throw (New-Object OperationCanceledException '当前剪贴板不是可保留的普通文字，已停止粘贴；请先复制一段普通文字后再试。')
    }
    $previous = $null
    if ($hadText) { $previous = [Windows.Forms.Clipboard]::GetText() }
    [Windows.Forms.Clipboard]::SetDataObject($value, $true, 5, 100)
    if ([Windows.Forms.Clipboard]::GetText() -cne $value) {
        throw (New-Object OperationCanceledException '桌面剪贴板未确认，文字尚未粘贴。')
    }
    try {
        Send-Key 'Control_L+v'
        Start-Sleep -Milliseconds 200
    } finally {
        if ([Windows.Forms.Clipboard]::ContainsText() -and [Windows.Forms.Clipboard]::GetText() -ceq $value) {
            if ($hadText) { [Windows.Forms.Clipboard]::SetDataObject($previous, $true, 5, 100) } else { [Windows.Forms.Clipboard]::Clear() }
        }
    }
}

function Invoke-DesktopEvent($gesture) {
    $kind = $gesture.kind
    if (@('click', 'scroll', 'drag') -contains $kind) { Move-Pointer ([double]$gesture.x) ([double]$gesture.y) }
    if ($kind -eq 'click') {
        for ($index = 0; $index -lt $gesture.clicks; $index++) {
            try { Send-Button $gesture.button $true } finally { Send-Button $gesture.button $false }
            if ($index -eq 0 -and $gesture.clicks -eq 2) { Start-Sleep -Milliseconds 70 }
        }
    } elseif ($kind -eq 'scroll') {
        # The page counts about ten units per wheel notch; Windows counts 120, and up is positive.
        if ([double]$gesture.delta_y -ne 0) { [ClaudeBridge.Native]::Mouse(0, 0, 0x0800, [int][Math]::Round(-12 * [double]$gesture.delta_y)) }
        if ([double]$gesture.delta_x -ne 0) { [ClaudeBridge.Native]::Mouse(0, 0, 0x1000, [int][Math]::Round(12 * [double]$gesture.delta_x)) }
    } elseif ($kind -eq 'drag') {
        try {
            Send-Button 1 $true
            for ($index = 1; $index -le 12; $index++) {
                Move-Pointer ([double]$gesture.x + ([double]$gesture.to_x - [double]$gesture.x) * $index / 12) ([double]$gesture.y + ([double]$gesture.to_y - [double]$gesture.y) * $index / 12)
                Start-Sleep -Milliseconds 10
            }
        } finally { Send-Button 1 $false }
    } elseif ($kind -eq 'key') {
        Send-Key $gesture.key
    } else {
        Send-Text $gesture.text
    }
}

# --- Desktop side: viewers, frame grants and receipts -------------------------------

function Remove-Expired {
    $now = Get-Now
    foreach ($viewer in @($script:Viewers.Keys)) {
        if ($now - $script:Viewers[$viewer].seen -gt $script:ViewerTtl) { [void](Close-Viewer $viewer) }
    }
    foreach ($frame in @($script:Grants.Keys)) {
        if ($script:Grants[$frame].expires -lt $now) { $script:Grants.Remove($frame) }
    }
}

function Assert-Unlocked {
    if (-not (Test-DesktopUnlocked)) { throw 'Windows 桌面已锁定或正在显示系统确认界面，请先在那台电脑上解锁。' }
}

function Get-GeometryKey {
    $geometry = Get-DesktopGeometry
    return ('{0},{1},{2},{3}' -f $geometry.X, $geometry.Y, $geometry.Width, $geometry.Height)
}

function Get-Frame([string]$viewer, $knownHash) {
    [void](Assert-Id $viewer)
    Remove-Expired
    if (-not $script:Viewers.ContainsKey($viewer) -and $script:Viewers.Count -ge 16) { throw '桌面查看设备已达到上限，请先关闭其他查看窗口。' }
    Assert-Unlocked
    $geometry = Get-DesktopGeometry
    $shot = Get-ScreenFrame
    if ($null -eq $shot.Bytes -or $shot.Bytes.Length -lt 4 -or $shot.Bytes.Length -gt $script:MaxJpeg) { throw '桌面画面超过传输尺寸上限。' }
    $now = Get-Now
    if (-not $script:Viewers.ContainsKey($viewer)) { $script:Viewers[$viewer] = @{ clicked = 0.0; seen = $now } }
    $script:Viewers[$viewer].seen = $now
    $frame = [guid]::NewGuid().ToString('N')
    $script:Grants[$frame] = @{ viewer = $viewer; geometry = (Get-GeometryKey); expires = $now + $script:FrameTtl; created = $now }
    $own = @($script:Grants.Keys | Where-Object { $script:Grants[$_].viewer -eq $viewer } | Sort-Object { $script:Grants[$_].created })
    if ($own.Count -gt 8) { foreach ($old in $own[0..($own.Count - 9)]) { $script:Grants.Remove($old) } }
    $sha = [Security.Cryptography.SHA256]::Create()
    try { $hash = -join ($sha.ComputeHash([byte[]]$shot.Bytes) | ForEach-Object { $_.ToString('x2') }) } finally { $sha.Dispose() }
    $unchanged = ($knownHash -is [string]) -and ($knownHash -ceq $hash)
    $image = ''
    if (-not $unchanged) { $image = [Convert]::ToBase64String([byte[]]$shot.Bytes) }
    return @{ session_id = $script:SessionId; frame_id = $frame; captured_at = $now; expires_at = $now + $script:FrameTtl
              mime = 'image/jpeg'; image_base64 = $image; image_hash = $hash; unchanged = $unchanged
              width = $shot.Width; height = $shot.Height; desktop_width = $geometry.Width; desktop_height = $geometry.Height }
}

function Invoke-Input($request) {
    $viewer = Assert-Id (Get-Field $request 'viewer_id')
    $session = Assert-Id (Get-Field $request 'session_id')
    $frame = Assert-Id (Get-Field $request 'frame_id')
    $requestId = Assert-Id (Get-Field $request 'request_id')
    $fingerprint = Assert-Id (Get-Field $request 'fingerprint') 64
    $gesture = Get-Field $request 'event'
    Test-Event $gesture
    $saved = Read-Receipt $requestId
    if ($null -ne $saved) {
        if ((Get-Field $saved 'viewer_id') -ne $viewer -or (Get-Field $saved 'fingerprint') -cne $fingerprint) {
            throw '该桌面输入编号已用于其他操作，不会再次执行。'
        }
        return Get-ReceiptStatus $viewer $requestId $fingerprint
    }
    $record = @{ request_id = $requestId; viewer_id = $viewer; fingerprint = $fingerprint; state = 'not_applied'; created_at = (Get-Now) }
    $attempted = $false
    try {
        Remove-Expired
        $now = Get-Now
        $grant = $script:Grants[$frame]
        if (-not $script:Viewers.ContainsKey($viewer) -or $null -eq $grant -or $grant.viewer -ne $viewer -or $session -ne $script:SessionId -or $grant.expires -lt $now) {
            throw '画面或桌面会话已过期，请刷新后再操作。'
        }
        if ((Get-GeometryKey) -ne $grant.geometry) { throw 'Windows 桌面尺寸已变化，请重新打开桌面。' }
        Assert-Unlocked
        if ($gesture.kind -eq 'text' -and ($script:Viewers[$viewer].clicked -le 0 -or $now - $script:Viewers[$viewer].clicked -gt 120)) {
            throw '请先在桌面画面中点击目标输入框，再发送文字。'
        }
        $record.state = 'pending'
        Write-Receipt $record
        try {
            $attempted = $true
            Invoke-DesktopEvent $gesture
            $record.state = 'applied'
            if ($gesture.kind -eq 'click') { $script:Viewers[$viewer].clicked = $now }
        } catch [OperationCanceledException] {
            # A checked refusal before any key or button was sent.
            $record.state = 'not_applied'
            $record.reason = $_.Exception.Message
        } catch {
            $record.state = 'unknown'
            $record.reason = '桌面输入结果未确认，请查看新画面；不会自动重试。'
            foreach ($current in @($script:Viewers.Keys)) { $script:Viewers[$current].clicked = 0.0 }
        } finally {
            $script:LastInput = Get-Now
            $script:Grants.Clear()
        }
        Write-Receipt $record
    } catch {
        if ($attempted) {
            $record.state = 'unknown'
            $record.reason = '桌面输入结果未确认，请查看新画面；不会自动重试。'
        } else {
            $record.state = 'not_applied'
            $record.reason = $_.Exception.Message
        }
        Write-Receipt $record
    }
    return Get-ReceiptStatus $viewer $requestId $fingerprint
}

function Close-Viewer([string]$viewer) {
    [void](Assert-Id $viewer)
    $script:Viewers.Remove($viewer)
    foreach ($frame in @($script:Grants.Keys)) {
        if ($script:Grants[$frame].viewer -eq $viewer) { $script:Grants.Remove($frame) }
    }
    return @{ closed = $true; viewer_id = $viewer }
}

function Invoke-AgentRequest([string]$line) {
    # One request line in, one answer line out. Never throws.
    $number = $null
    try {
        $request = $line | ConvertFrom-Json
        $number = Get-Field $request 'id'
        $action = Get-Field $request 'action'
        if ($action -eq 'desktop_frame') { $result = Get-Frame (Get-Field $request 'viewer_id') (Get-Field $request 'image_hash') }
        elseif ($action -eq 'desktop_input') { $result = Invoke-Input $request }
        elseif ($action -eq 'desktop_input_status') { $result = Get-ReceiptStatus (Get-Field $request 'viewer_id') (Get-Field $request 'request_id') (Get-Field $request 'fingerprint') }
        elseif ($action -eq 'desktop_close') { $result = Close-Viewer (Get-Field $request 'viewer_id') }
        else { throw '不支持的桌面查看器操作。' }
        $result.id = $number
        $result.ok = $true
        return ConvertTo-AsciiJson $result
    } catch {
        return ConvertTo-AsciiJson @{ id = $number; ok = $false; error = [string]$_.Exception.Message }
    }
}

function Invoke-Agent {
    Initialize-Desktop
    [void](Get-ReceiptFolder)
    # Receipts are only needed while a viewer may still ask about them.
    Get-ChildItem -LiteralPath (Get-ReceiptFolder) -File | Where-Object { $_.LastWriteTimeUtc -lt [DateTime]::UtcNow.AddDays(-7) } | Remove-Item -Force -ErrorAction SilentlyContinue
    $user = [Security.Principal.WindowsIdentity]::GetCurrent().User
    $security = New-Object IO.Pipes.PipeSecurity
    $security.AddAccessRule((New-Object IO.Pipes.PipeAccessRule($user, [IO.Pipes.PipeAccessRights]::FullControl, [Security.AccessControl.AccessControlType]::Allow)))
    $started = Get-Now
    $everOpened = $false
    $encoding = New-Object Text.UTF8Encoding $false
    while ($true) {
        try {
            $server = New-Object IO.Pipes.NamedPipeServerStream((Get-PipeName), [IO.Pipes.PipeDirection]::InOut, 1,
                [IO.Pipes.PipeTransmissionMode]::Byte, [IO.Pipes.PipeOptions]::Asynchronous, 65536, 65536, $security)
        } catch {
            # Usually another agent of this user already serves the pipe.
            [IO.File]::WriteAllText((Join-Path $script:Root 'agent-last-error.txt'), [string]$_.Exception.Message)
            return
        }
        try {
            $waiting = $server.BeginWaitForConnection($null, $null)
            while (-not $waiting.AsyncWaitHandle.WaitOne(500)) {
                Remove-Expired
                if (($everOpened -and $script:Viewers.Count -eq 0) -or (-not $everOpened -and (Get-Now) - $started -gt 15)) { return }
            }
            $server.EndWaitForConnection($waiting)
            $reader = New-Object IO.StreamReader($server, $encoding, $false, 65536, $true)
            $writer = New-Object IO.StreamWriter($server, $encoding, 65536, $true)
            $line = $reader.ReadLine()
            if ($null -ne $line -and $line.Length -le 300000) {
                $writer.WriteLine((Invoke-AgentRequest $line))
                $writer.Flush()
                $server.WaitForPipeDrain()
            }
            $everOpened = $everOpened -or $script:Viewers.Count -gt 0
        } catch {
            # A viewer that went away mid-request; the next connection starts clean.
        } finally {
            $server.Dispose()
        }
    }
}

# --- SSH side -----------------------------------------------------------------------

function Open-AgentPipe([int]$milliseconds) {
    $client = New-Object IO.Pipes.NamedPipeClientStream('.', (Get-PipeName), [IO.Pipes.PipeDirection]::InOut)
    try {
        $client.Connect($milliseconds)
        # The pipe must belong to this user (or to Administrators when the agent runs elevated).
        $owner = $client.GetAccessControl().GetOwner([Security.Principal.SecurityIdentifier]).Value
        if ($owner -ne [Security.Principal.WindowsIdentity]::GetCurrent().User.Value -and $owner -ne 'S-1-5-32-544') { throw 'pipe owner' }
        return $client
    } catch {
        $client.Dispose()
        return $null
    }
}

function Start-Agent {
    try { Start-ScheduledTask -TaskName $script:TaskName } catch { throw 'Windows 桌面助手尚未安装。请在 Bridge 的「小工具 → 配置 Windows 主机」重新安装。' }
    $deadline = (Get-Now) + 10
    while ((Get-Now) -lt $deadline) {
        $client = Open-AgentPipe 500
        if ($null -ne $client) { return $client }
        Start-Sleep -Milliseconds 200
    }
    throw 'Windows 桌面助手未能启动。请确认这个用户已在那台电脑登录，且桌面没有锁定。'
}

function Send-ToAgent([string]$line, $request) {
    $action = Get-Field $request 'action'
    $number = Get-Field $request 'id'
    if ($action -eq 'desktop_input_status') {
        $status = Get-ReceiptStatus (Get-Field $request 'viewer_id') (Get-Field $request 'request_id') (Get-Field $request 'fingerprint')
        $status.id = $number; $status.ok = $true
        return ConvertTo-AsciiJson $status
    }
    $client = Open-AgentPipe 1500
    if ($null -eq $client) {
        if ($action -eq 'desktop_close') { return ConvertTo-AsciiJson @{ id = $number; ok = $true; closed = $true; viewer_id = (Get-Field $request 'viewer_id') } }
        if ($action -eq 'desktop_input') {
            # Never start a desktop session for an input, and never repeat one.
            $viewer = Assert-Id (Get-Field $request 'viewer_id'); $requestId = Assert-Id (Get-Field $request 'request_id')
            $fingerprint = Assert-Id (Get-Field $request 'fingerprint') 64
            Test-Event (Get-Field $request 'event')
            $saved = Read-Receipt $requestId
            if ($null -ne $saved -and ((Get-Field $saved 'viewer_id') -ne $viewer -or (Get-Field $saved 'fingerprint') -cne $fingerprint)) {
                throw '该桌面输入编号已被使用，不会重试。'
            }
            if ($null -eq $saved) {
                Write-Receipt @{ request_id = $requestId; viewer_id = $viewer; fingerprint = $fingerprint; state = 'not_applied'
                                 created_at = (Get-Now); reason = '桌面共享已关闭，请重新打开画面。' }
            }
            $status = Get-ReceiptStatus $viewer $requestId $fingerprint
            $status.id = $number; $status.ok = $true
            return ConvertTo-AsciiJson $status
        }
        if ($action -ne 'desktop_frame') { throw '不支持的桌面查看器操作。' }
        $client = Start-Agent
    }
    try {
        $encoding = New-Object Text.UTF8Encoding $false
        $writer = New-Object IO.StreamWriter($client, $encoding, 65536, $true)
        $reader = New-Object IO.StreamReader($client, $encoding, $false, 65536, $true)
        $writer.WriteLine($line)
        $writer.Flush()
        $answer = $reader.ReadLine()
        if ([string]::IsNullOrEmpty($answer)) { throw 'Windows 桌面助手没有应答，操作结果未确认。' }
        return $answer
    } finally {
        $client.Dispose()
    }
}

function Invoke-Relay {
    $encoding = New-Object Text.UTF8Encoding $false
    $reader = New-Object IO.StreamReader([Console]::OpenStandardInput(), $encoding)
    $writer = New-Object IO.StreamWriter([Console]::OpenStandardOutput(), $encoding)
    $writer.AutoFlush = $true
    $writer.WriteLine((ConvertTo-AsciiJson @{ ok = $true; serve = 'desktop'; helper = 'windows'; version = $script:HelperVersion }))
    while ($true) {
        $line = $reader.ReadLine()
        if ($null -eq $line -or $line.Length -gt 300000) { return }
        if ($line.Trim().Length -eq 0) { continue }
        $number = $null
        try {
            $request = $line | ConvertFrom-Json
            $number = Get-Field $request 'id'
            $answer = Send-ToAgent $line $request
        } catch {
            $answer = ConvertTo-AsciiJson @{ id = $number; ok = $false; error = [string]$_.Exception.Message }
        }
        $writer.WriteLine($answer)
    }
}

function Test-SignedIn {
    # A desktop shell in a normal session means somebody is signed in at the console or over RDP.
    return @(Get-Process -Name explorer -ErrorAction SilentlyContinue | Where-Object { $_.SessionId -ne 0 }).Count -gt 0
}

function Invoke-Setup {
    [void](New-Item -ItemType Directory -Force -Path $script:Root)
    [void](Get-ReceiptFolder)
    $argument = '-NoLogo -NoProfile -STA -WindowStyle Hidden -ExecutionPolicy Bypass -File "{0}" -Mode agent' -f $PSCommandPath
    $action = New-ScheduledTaskAction -Execute 'powershell.exe' -Argument $argument
    # Interactive: the task runs only inside this user's signed-in desktop, with no stored password.
    $principal = New-ScheduledTaskPrincipal -UserId ([Security.Principal.WindowsIdentity]::GetCurrent().Name) -LogonType Interactive -RunLevel Limited
    $settings = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -MultipleInstances IgnoreNew -ExecutionTimeLimit ([TimeSpan]::Zero)
    [void](Register-ScheduledTask -TaskName $script:TaskName -Action $action -Principal $principal -Settings $settings -Force)
    return @{ ok = $true; configured = $true; version = $script:HelperVersion; computer = $env:COMPUTERNAME; interactive = (Test-SignedIn) }
}

function Invoke-Probe {
    $task = $null
    try { $task = Get-ScheduledTask -TaskName $script:TaskName -ErrorAction Stop } catch { }
    if ($null -eq $task) { throw 'Windows 桌面助手尚未安装。请在 Bridge 的「小工具 → 配置 Windows 主机」安装。' }
    return @{ ok = $true; version = $script:HelperVersion; computer = $env:COMPUTERNAME; interactive = (Test-SignedIn) }
}

if ($Mode -eq 'relay') { Invoke-Relay }
elseif ($Mode -eq 'agent') { Invoke-Agent }
elseif ($Mode -eq 'setup' -or $Mode -eq 'probe') {
    try {
        if ($Mode -eq 'setup') { $outcome = Invoke-Setup } else { $outcome = Invoke-Probe }
    } catch {
        $outcome = @{ ok = $false; error = [string]$_.Exception.Message }
    }
    [Console]::Out.WriteLine((ConvertTo-AsciiJson $outcome))
}
