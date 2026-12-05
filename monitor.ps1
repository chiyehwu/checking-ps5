<#
.SYNOPSIS
    PS5 Slim / PS5 Pro / PS5 GTA 6 手把 跨平台庫存與價格監控（Windows 原生零相依 PowerShell 版）
.DESCRIPTION
    與 monitor.py 共用同一份 config.json 與 .env，免安裝 Python 即可在本機執行單次巡檢或 30 秒高頻常駐監控。
.EXAMPLE
    powershell -ExecutionPolicy Bypass -File .\monitor.ps1
    powershell -ExecutionPolicy Bypass -File .\monitor.ps1 -Daemon -Interval 30
    powershell -ExecutionPolicy Bypass -File .\monitor.ps1 -TestNotify
#>
param(
    [int]$Rounds = 1,
    [int]$Interval = 0,
    [switch]$Daemon,
    [switch]$TestNotify
)

$ErrorActionPreference = 'Stop'
$ProgressPreference = 'SilentlyContinue'
[Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12
[Console]::OutputEncoding = [System.Text.Encoding]::UTF8

$BaseDir = Split-Path -Parent $MyInvocation.MyCommand.Path
$ConfigPath = Join-Path $BaseDir 'config.json'
$StatePath = Join-Path $BaseDir 'state.json'
$ReportDir = Join-Path $BaseDir 'reports'
$EnvPath = Join-Path $BaseDir '.env'

$DefaultHeaders = @{
    'User-Agent'      = 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36'
    'Accept'          = 'text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8'
    'Accept-Language' = 'zh-TW,zh;q=0.9,en;q=0.8'
}

function Load-DotEnv($path) {
    if (-not (Test-Path $path)) { return }
    Get-Content $path -Encoding UTF8 | ForEach-Object {
        $line = $_.Trim()
        if ($line -and -not $line.StartsWith('#') -and $line.Contains('=')) {
            $idx = $line.IndexOf('=')
            $k = $line.Substring(0, $idx).Trim()
            $v = $line.Substring($idx + 1).Trim().Trim('"').Trim("'")
            if ($k -and -not [Environment]::GetEnvironmentVariable($k)) {
                [Environment]::SetEnvironmentVariable($k, $v, 'Process')
            }
        }
    }
}

function Now-TwStr {
    return (Get-Date).ToString('yyyy-MM-dd HH:mm:ss')
}

function Parse-Price($text) {
    if (-not $text) { return $null }
    if ([string]$text -match '(\d[\d,]{2,})') {
        $num = $Matches[1] -replace ',', ''
        $out = 0
        if ([int]::TryParse($num, [ref]$out)) { return $out }
    }
    return $null
}

function Test-ContainsAny($text, $keywords) {
    if (-not $text -or -not $keywords) { return $false }
    $low = $text.ToLower()
    foreach ($kw in $keywords) {
        if ($kw -and $low.Contains($kw.ToLower())) { return $true }
    }
    return $false
}

function Classify-Target($name, $fallback = '') {
    $low = $name.ToLower()
    if (($low.Contains('gta') -or $low.Contains('grand theft auto')) -and ($low.Contains('dualsense') -or $name.Contains('控制器') -or $name.Contains('手把'))) {
        return 'gta6_controller'
    }
    if ($low.Contains('ps5 pro') -or $low.Contains('playstation 5 pro') -or $low.Contains('playstation®5 pro') -or $low.Contains('cfi-7018') -or $low.Contains('cfi-7118')) {
        return 'ps5_pro'
    }
    if ($low.Contains('ps5') -or $low.Contains('playstation 5') -or $low.Contains('playstation®5')) {
        if ($name.Contains('數位') -or $low.Contains('digital') -or $low.Contains('2118b') -or $low.Contains('2018b')) {
            return 'ps5_slim_digital'
        }
        if ($low.Contains('slim') -or $name.Contains('薄型') -or $name.Contains('光碟版') -or $low.Contains('2118a') -or $low.Contains('2018a')) {
            return 'ps5_slim_disc'
        }
    }
    if ($fallback) { return $fallback }
    return $null
}

function Test-WafBlocked($statusCode, $body) {
    if ($statusCode -in @(403, 429, 503)) { return $true }
    if (-not $body) { return $false }
    $low = $body.ToLower()
    foreach ($m in @('access denied', 'edgesuite.net', 'aws-waf-challenge', 'awswaf', 'cf-browser-verification', 'just a moment...')) {
        if ($low.Contains($m)) { return $true }
    }
    return $false
}

function New-ItemResult($id, $platform, $name, $url, $status, $category = '', $price = $null, $qty = $null, $bundle = $false, $note = '') {
    return [PSCustomObject]@{
        id         = $id
        platform   = $platform
        category   = $category
        name       = $name
        url        = $url
        status     = $status
        price      = $price
        qty        = $qty
        bundle     = [bool]$bundle
        note       = $note
        checked_at = (Now-TwStr)
    }
}

function Invoke-SafeGet($url, $headers, $timeoutSec) {
    try {
        $resp = Invoke-WebRequest -Uri $url -Headers $headers -TimeoutSec $timeoutSec -UseBasicParsing
        $text = $resp.Content
        if ($resp.RawContentStream -and $resp.RawContentStream.Length -gt 0) {
            $resp.RawContentStream.Position = 0
            $sr = New-Object System.IO.StreamReader($resp.RawContentStream, [System.Text.Encoding]::UTF8)
            $text = $sr.ReadToEnd()
            $sr.Close()
        }
        return @{ ok = $true; code = [int]$resp.StatusCode; content = $text; err = '' }
    } catch {
        $code = 0
        $body = ''
        if ($_.Exception.Response) {
            try { $code = [int]$_.Exception.Response.StatusCode } catch {}
            try {
                $sr = New-Object System.IO.StreamReader($_.Exception.Response.GetResponseStream())
                $body = $sr.ReadToEnd()
                $sr.Close()
            } catch {}
        }
        return @{ ok = $false; code = $code; content = $body; err = $_.Exception.Message }
    }
}

function Check-Sony($cfg, $timeout) {
    $results = @()
    $scanner = $cfg.discovery_scanners.sony_category
    if (-not $scanner -or -not $scanner.enabled) { return $results }

    $directByUrl = @{}
    foreach ($t in $cfg.direct_targets) {
        if ($t.adapter -eq 'sony') { $directByUrl[$t.url] = $t }
    }
    $seen = @{}

    $res = Invoke-SafeGet $scanner.url $DefaultHeaders $timeout
    if (-not $res.ok -or (Test-WafBlocked $res.code $res.content)) {
        $st = if (Test-WafBlocked $res.code $res.content) { 'BLOCKED' } else { 'ERROR' }
        $results += New-ItemResult 'sony_category' 'Sony Store 台灣官網' 'PS5 專區分類頁' $scanner.url $st '' $null $null $false ($res.err)
        return $results
    }

    $cards = [regex]::Matches($res.content, '<li class="solid-shadow__item"[\s\S]*?</li>')
    foreach ($c in $cards) {
        $h = $c.Value
        $sku = if ($h -match 'data-product-id="([^"]+)"') { $Matches[1].Trim() } else { '' }
        $href = if ($h -match 'href="(/product/show/[^"]+)"') { $Matches[1].Trim() } else { '' }
        $rawName = if ($h -match '<div class="name clamp-2">([^<]+)</div>') { [System.Net.WebUtility]::HtmlDecode($Matches[1].Trim()) } else { '' }
        if (-not $href -or -not $rawName) { continue }

        $itemUrl = 'https://store.sony.com.tw' + $href
        $price = if ($h -match '<strong class="price__new">([^<]+)</strong>') { Parse-Price $Matches[1] } else { $null }
        $alertText = if ($h -match '<span class="alert">([^<]+)</span>') { $Matches[1].Trim() } else { '' }

        $meta = $directByUrl[$itemUrl]
        if ($meta) {
            $itemId = $meta.id
            $displayName = $meta.name
            $cat = $meta.category
        } else {
            if (Test-ContainsAny $rawName $cfg.exclude_keywords) { continue }
            $cat = Classify-Target $rawName
            if (-not $cat) { continue }
            $itemId = "sony_$sku"
            $displayName = if ($sku -and -not $rawName.Contains($sku)) { "$rawName ($sku)" } else { $rawName }
        }

        $status = 'IN_STOCK'
        if ($alertText -match '缺貨|售完|停售|補貨') { $status = 'OUT_OF_STOCK' }
        elseif ($alertText -match '預購') { $status = 'PREORDER' }

        $seen[$itemUrl] = $true
        $results += New-ItemResult $itemId 'Sony Store 台灣官網' $displayName $itemUrl $status $cat $price $null (Test-ContainsAny $rawName $cfg.bundle_keywords) $alertText
    }
    return $results
}

function Check-AcerGaming($cfg, $timeout) {
    $results = @()
    $hdrs = @{}
    foreach ($k in $DefaultHeaders.Keys) { $hdrs[$k] = $DefaultHeaders[$k] }
    $cookie = [Environment]::GetEnvironmentVariable('ACERGAMING_COOKIE')
    if ($cookie) { $hdrs['Cookie'] = $cookie.Trim() }

    $checked = @{}

    function Inspect-AcerDetail($itemId, $name, $url, $cat) {
        $res = Invoke-SafeGet $url $hdrs $timeout
        if (-not $res.ok -or (Test-WafBlocked $res.code $res.content)) {
            $st = if (Test-WafBlocked $res.code $res.content) { 'BLOCKED' } else { 'ERROR' }
            return New-ItemResult $itemId '宏碁遊戲' $name $url $st $cat $null $null $false ($res.err)
        }
        $html = $res.content
        $qty = $null
        if ($html -match '<main[^>]*data-qty="(\d+)"') { $qty = [int]$Matches[1] }

        $price = $null
        if ($html -match '"lowPrice"\s*:\s*(\d+)') { $price = [int]$Matches[1] }
        elseif ($html -match 'data-price="([\d,]+)"') { $price = Parse-Price $Matches[1] }

        $status = 'OUT_OF_STOCK'
        $note = ''
        if ($null -ne $qty) {
            if ($qty -gt 0) {
                $status = if ($name.Contains('預購')) { 'PREORDER' } else { 'IN_STOCK' }
                $note = "庫存 $qty"
            } else {
                $status = 'OUT_OF_STOCK'
                $note = '庫存 0'
            }
        } elseif ($html -match '貨到通知|已售完|補貨中') {
            $status = 'OUT_OF_STOCK'
            $note = '貨到通知'
        } elseif ($html -match 'addcartButton' -and $html -match '加入購物車') {
            $status = 'IN_STOCK'
            $note = '可加入購物車'
        }

        return New-ItemResult $itemId '宏碁遊戲' $name $url $status $cat $price $qty (Test-ContainsAny $name $cfg.bundle_keywords) $note
    }

    foreach ($t in $cfg.direct_targets) {
        if ($t.adapter -ne 'acergaming') { continue }
        $cleanUrl = ($t.url -split '\?')[0]
        $checked[$cleanUrl] = $true
        $results += Inspect-AcerDetail $t.id $t.name $t.url $t.category
    }

    $scanner = $cfg.discovery_scanners.acergaming_categories
    if ($scanner -and $scanner.enabled) {
        foreach ($catUrl in $scanner.urls) {
            $res = Invoke-SafeGet $catUrl $hdrs $timeout
            if (-not $res.ok -or (Test-WafBlocked $res.code $res.content)) { continue }
            $txt = $res.content
            $links = [regex]::Matches($txt, 'href="(https://www\.acergaming\.com/product/detail/[^"]+)"') |
                ForEach-Object { ($_.Groups[1].Value -split '\?')[0] } | Select-Object -Unique
            foreach ($u in $links) {
                if ($checked.ContainsKey($u)) { continue }
                $idx = $txt.IndexOf($u)
                $start = [Math]::Max(0, $idx - 250)
                $ctx = $txt.Substring($start, [Math]::Min(1800, $txt.Length - $start))
                $title = if ($ctx -match '<span class="tit[^"]*">([^<]+)</span>') { [System.Net.WebUtility]::HtmlDecode($Matches[1].Trim()) }
                         elseif ($ctx -match '<h3[^>]*>([^<]+)</h3>') { [System.Net.WebUtility]::HtmlDecode($Matches[1].Trim()) }
                         else { '' }
                if (-not $title -or (Test-ContainsAny $title $cfg.exclude_keywords)) { continue }
                $cat = Classify-Target $title
                if (-not $cat) { continue }
                $checked[$u] = $true
                $slug = ($u -split '/')[-1]
                $results += Inspect-AcerDetail "acer_$slug" $title $u $cat
            }
        }
    }
    return $results
}

function Check-Bahamut($cfg, $timeout) {
    $results = @()
    $seenSn = @{}

    foreach ($t in $cfg.direct_targets) {
        if ($t.adapter -ne 'bahamut') { continue }
        if ($t.url -match 'sn=(\d+)') { $seenSn[$Matches[1]] = $true }
        $res = Invoke-SafeGet $t.url $DefaultHeaders $timeout
        if (-not $res.ok -or (Test-WafBlocked $res.code $res.content)) {
            $st = if (Test-WafBlocked $res.code $res.content) { 'BLOCKED' } else { 'ERROR' }
            $results += New-ItemResult $t.id '巴哈姆特商城' $t.name $t.url $st $t.category $null $null $false ($res.err)
            continue
        }
        $html = $res.content
        $price = $null
        if ($html -match '"price"\s*:\s*"?([\d,]+)"?') { $price = Parse-Price $Matches[1] }
        elseif ($html -match 'NT\$?\s*([\d,]+)') { $price = Parse-Price $Matches[1] }
        $status = 'OUT_OF_STOCK'
        $note = '未見購買按鈕'
        if ($html -match '補貨通知我|已售完|缺貨|停止訂購|已結束') { $status = 'OUT_OF_STOCK'; $note = '補貨通知/缺貨' }
        elseif ($html -match '立即預購|我要預購') { $status = 'PREORDER'; $note = '開放預購' }
        elseif ($html -match '我要購買|立即購買|加入購物車') { $status = 'IN_STOCK'; $note = '可購買' }
        $results += New-ItemResult $t.id '巴哈姆特商城' $t.name $t.url $status $t.category $price $null (Test-ContainsAny $t.name $cfg.bundle_keywords) $note
    }

    $scanner = $cfg.discovery_scanners.bahamut_keywords
    if ($scanner -and $scanner.enabled) {
        foreach ($q in $scanner.queries) {
            $kwEnc = [Uri]::EscapeDataString($q.keyword)
            $res = Invoke-SafeGet "https://buy.gamer.com.tw/search.php?kw=$kwEnc" $DefaultHeaders $timeout
            if (-not $res.ok -or (Test-WafBlocked $res.code $res.content)) { continue }
            $cards = $res.content -split '<div class="products-card">'
            foreach ($b in ($cards | Select-Object -Skip 1)) {
                $chunk = $b.Substring(0, [Math]::Min(1200, $b.Length))
                $sn = if ($chunk -match 'atmItem\.php\?sn=(\d+)') { $Matches[1] } else { '' }
                if (-not $sn -or $seenSn.ContainsKey($sn)) { continue }
                $title = if ($chunk -match 'class="products-name" title="([^"]+)"') { [System.Net.WebUtility]::HtmlDecode($Matches[1].Trim()) } else { '' }
                if (-not $title -or (Test-ContainsAny $title $cfg.exclude_keywords)) { continue }
                $cat = Classify-Target $title
                if (-not $cat) { continue }
                $seenSn[$sn] = $true
                $price = if ($chunk -match 'class="products-price">([^<]+)</p>') { Parse-Price $Matches[1] } else { $null }
                $btn = if ($chunk -match 'class="btn-buy-now[^"]*"[^>]*>([^<]+)</a>') { $Matches[1].Trim() } else { '' }
                $status = 'OUT_OF_STOCK'
                if ($btn -match '補貨|售完|缺貨') { $status = 'OUT_OF_STOCK' }
                elseif ($btn -match '預購') { $status = 'PREORDER' }
                elseif ($btn -match '購買|搶購') { $status = 'IN_STOCK' }
                $results += New-ItemResult "baha_$sn" '巴哈姆特商城' $title "https://buy.gamer.com.tw/atmItem.php?sn=$sn" $status $cat $price $null (Test-ContainsAny $title $cfg.bundle_keywords) $btn
            }
        }
    }
    return $results
}

function Check-PChome($cfg, $timeout) {
    $results = @()
    $scanner = $cfg.discovery_scanners.pchome_keywords
    if (-not $scanner -or -not $scanner.enabled) { return $results }

    $candidates = @{}
    foreach ($q in $scanner.queries) {
        $kwEnc = [Uri]::EscapeDataString($q.keyword)
        $url = "https://ecshweb.pchome.com.tw/search/v4.3/all/results?q=$kwEnc&page=1&sort=sale/dc"
        $res = Invoke-SafeGet $url $DefaultHeaders $timeout
        if (-not $res.ok -or (Test-WafBlocked $res.code $res.content)) {
            $st = if (Test-WafBlocked $res.code $res.content) { 'BLOCKED' } else { 'ERROR' }
            $results += New-ItemResult "pchome_q_$($q.keyword)" 'PChome 24h' "搜尋 $($q.keyword)" $url $st '' $null $null $false ($res.err)
            continue
        }
        try {
            $json = $res.content | ConvertFrom-Json
            foreach ($prod in $json.Prods) {
                $prodId = $prod.Id
                $name = $prod.Name
                $price = $prod.Price
                if (-not $prodId -or -not $name -or $candidates.ContainsKey($prodId)) { continue }
                if (Test-ContainsAny $name $cfg.exclude_keywords) { continue }
                $cat = Classify-Target $name
                if (-not $cat) { continue }
                if ($cat -ne 'gta6_controller' -and $price -and ([int]$price -lt 10000)) { continue }
                $candidates[$prodId] = @{ id = $prodId; name = $name; price = [int]$price; category = $cat }
            }
        } catch {}
    }

    if ($candidates.Count -eq 0) { return $results }

    $prodIds = @($candidates.Keys)
    $btnMap = @{}
    for ($i = 0; $i -lt $prodIds.Count; $i += 20) {
        $end = [Math]::Min($i + 19, $prodIds.Count - 1)
        $chunk = $prodIds[$i..$end] -join ','
        $btnUrl = "https://ecapi-cdn.pchome.com.tw/ecshop/prodapi/v2/prod/button&id=$chunk"
        $bres = Invoke-SafeGet $btnUrl $DefaultHeaders $timeout
        if ($bres.ok) {
            try {
                $arr = $bres.content | ConvertFrom-Json
                foreach ($entry in $arr) {
                    $gid = if ($entry.Group) { $entry.Group } else { ($entry.Id -replace '-\d+$', '') }
                    $btnMap[$gid] = $entry
                }
            } catch {}
        }
    }

    foreach ($prodId in $candidates.Keys) {
        $info = $candidates[$prodId]
        $btn = $btnMap[$prodId]
        $btype = if ($btn) { $btn.ButtonType } else { '' }
        $qty = if ($btn) { $btn.Qty } else { $null }
        $saleStatus = if ($btn) { $btn.SaleStatus } else { $null }
        $priceP = if ($btn -and $btn.Price -and $btn.Price.P) { [int]$btn.Price.P } else { $info.price }

        $status = 'OUT_OF_STOCK'
        if ($btype -eq 'ForSale' -and ($null -eq $qty -or [int]$qty -gt 0) -and $saleStatus -eq 1) {
            $status = 'IN_STOCK'
        } elseif ($btype -eq 'PreOrder') {
            $status = 'PREORDER'
        }

        $results += New-ItemResult "pchome_$prodId" 'PChome 24h' $info.name "https://24h.pchome.com.tw/prod/$prodId" $status $info.category $priceP $qty (Test-ContainsAny $info.name $cfg.bundle_keywords) "$btype / qty=$qty"
    }
    return $results
}

function Check-TVGame($cfg, $timeout) {
    $results = @()
    $section = $cfg.discovery_scanners.tvgame_direct_urls
    if (-not $section -or -not $section.enabled -or -not $section.items) { return $results }
    foreach ($item in $section.items) {
        $res = Invoke-SafeGet $item.url $DefaultHeaders $timeout
        if (-not $res.ok -or (-not $res.content.Contains('SalePageIndexViewModel') -and (Test-WafBlocked $res.code $res.content))) {
            $st = if (Test-WafBlocked $res.code $res.content) { 'BLOCKED' } else { 'ERROR' }
            $note = if ($st -eq 'BLOCKED') { "網站 WAF 攔截 (HTTP $($res.code))，已略過不誤判" } else { $res.err }
            $results += New-ItemResult $item.id '普雷伊' $item.name $item.url $st $item.category $null $null $false $note
            continue
        }
        $html = $res.content
        $qty = $null
        $qMatches = [regex]::Matches($html, '"SellingQty"\s*:\s*(\d+)')
        if ($qMatches.Count -gt 0) {
            $qty = 0
            foreach ($qm in $qMatches) { $qty += [int]$qm.Groups[1].Value }
        }
        $price = if ($html -match '"Price"\s*:\s*(\d+(?:\.\d+)?)') { [int][double]$Matches[1] } else { $null }
        $isComingSoon = ($html -match '"IsComingSoon"\s*:\s*true')
        $isPreOrder = ($html -match '"SalePageKindDef"\s*:\s*"PreOrder"')

        $status = 'OUT_OF_STOCK'
        $note = '未讀到 SellingQty'
        if ($null -ne $qty) {
            if ($qty -gt 0 -and -not $isComingSoon) {
                $status = if ($isPreOrder) { 'PREORDER' } else { 'IN_STOCK' }
                $note = "庫存 $qty"
            } else {
                $status = 'OUT_OF_STOCK'
                $note = if ($isComingSoon) { '尚未開賣' } else { '庫存 0' }
            }
        }
        $results += New-ItemResult $item.id '普雷伊' $item.name $item.url $status $item.category $price $qty (Test-ContainsAny $item.name $cfg.bundle_keywords) $note
    }
    return $results
}

function Check-Momo($cfg, $timeout) {
    $results = @()
    $section = $cfg.discovery_scanners.momo_direct_urls
    if (-not $section -or -not $section.enabled -or -not $section.items) { return $results }
    $momoHdrs = @{}
    foreach ($k in $DefaultHeaders.Keys) { $momoHdrs[$k] = $DefaultHeaders[$k] }
    $momoHdrs['Referer'] = 'https://www.momoshop.com.tw/'

    foreach ($item in $section.items) {
        $res = Invoke-SafeGet $item.url $momoHdrs $timeout
        if (-not $res.ok -or (Test-WafBlocked $res.code $res.content)) {
            if ($item.url -match 'i_code=([A-Za-z0-9]+)') {
                $mobHdrs = @{}
                foreach ($k in $momoHdrs.Keys) { $mobHdrs[$k] = $momoHdrs[$k] }
                $mobHdrs['User-Agent'] = 'Mozilla/5.0 (iPhone; CPU iPhone OS 17_0 like Mac OS X) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/17.0 Mobile/15E148 Safari/604.1'
                $res = Invoke-SafeGet "https://m.momoshop.com.tw/goods.momo?i_code=$($Matches[1])" $mobHdrs $timeout
            }
        }
        if (-not $res.ok -or (Test-WafBlocked $res.code $res.content)) {
            $st = if (Test-WafBlocked $res.code $res.content) { 'BLOCKED' } else { 'ERROR' }
            $note = if ($st -eq 'BLOCKED') { "momo 防機器人攔截 (HTTP $($res.code))，已略過不誤判" } else { $res.err }
            $results += New-ItemResult $item.id 'momo 購物網' $item.name $item.url $st $item.category $null $null $false $note
            continue
        }
        $html = $res.content
        $price = $null
        if ($html -match '"price"\s*:\s*"?([\d,]+)"?') { $price = Parse-Price $Matches[1] }
        elseif ($html -match 'NT\$\s*([\d,]+)') { $price = Parse-Price $Matches[1] }
        $status = 'OUT_OF_STOCK'
        $note = '未見可購買標記'
        if ($html -match '售完補貨中|商品已售完|缺貨中|貨到通知|補貨通知') { $status = 'OUT_OF_STOCK'; $note = '售完/缺貨' }
        elseif ($html -match '立即預購|預購中|登記預購') { $status = 'PREORDER'; $note = '預購' }
        elseif ($html -match '加入購物車|直接購買|立即購買') { $status = 'IN_STOCK'; $note = '可購買' }
        $results += New-ItemResult $item.id 'momo 購物網' $item.name $item.url $status $item.category $price $null (Test-ContainsAny $item.name $cfg.bundle_keywords) $note
    }
    return $results
}

function Send-Telegram($message) {
    $token = [Environment]::GetEnvironmentVariable('TELEGRAM_BOT_TOKEN')
    $chatId = [Environment]::GetEnvironmentVariable('TELEGRAM_CHAT_ID')
    if (-not $token -or -not $chatId) {
        Write-Host '[提示] 未設定 TELEGRAM_BOT_TOKEN 或 TELEGRAM_CHAT_ID，跳過 Telegram 推播。'
        return $false
    }
    $apiUrl = "https://api.telegram.org/bot$($token.Trim())/sendMessage"
    $payload = @{
        chat_id                  = $chatId.Trim()
        text                     = $message
        disable_web_page_preview = $false
    } | ConvertTo-Json -Compress
    $bytes = [System.Text.Encoding]::UTF8.GetBytes($payload)
    try {
        $resp = Invoke-RestMethod -Uri $apiUrl -Method Post -ContentType 'application/json; charset=utf-8' -Body $bytes -TimeoutSec 15
        if ($resp.ok) {
            Write-Host '[Telegram] 推播成功！'
            return $true
        }
    } catch {
        Write-Host "[Telegram 錯誤] $($_.Exception.Message)"
    }
    return $false
}

function Get-StatusLabel($st) {
    switch ($st) {
        'IN_STOCK'     { return '有貨!' }
        'PREORDER'     { return '預購!' }
        'OUT_OF_STOCK' { return '缺貨' }
        'BLOCKED'      { return '受防護/略過' }
        'ERROR'        { return '錯誤' }
        default        { return $st }
    }
}

function Invoke-CheckRound($cfg, [bool]$forceNotify) {
    $timeout = if ($cfg.settings.request_timeout_seconds) { [int]$cfg.settings.request_timeout_seconds } else { 15 }

    $all = @()
    $all += Check-Sony $cfg $timeout
    $all += Check-AcerGaming $cfg $timeout
    $all += Check-Bahamut $cfg $timeout
    $all += Check-PChome $cfg $timeout
    $all += Check-Momo $cfg $timeout
    $all += Check-TVGame $cfg $timeout

    $state = @{}
    if (Test-Path $StatePath) {
        try {
            $rawState = Get-Content $StatePath -Raw -Encoding UTF8 | ConvertFrom-Json
            foreach ($prop in $rawState.PSObject.Properties) {
                $state[$prop.Name] = $prop.Value
            }
        } catch {}
    }

    $alerts = @()
    $nowStr = Now-TwStr
    Write-Host "`n===== 巡檢時間: $nowStr (共 $($all.Count) 筆) ====="

    foreach ($item in $all) {
        $tag = Get-StatusLabel $item.status
        $priceStr = if ($item.price) { "NT`$$([int]$item.price)" } else { '價格未知' }
        $bundleTag = if ($item.bundle) { ' [綁片/同捆]' } else { '' }
        $noteStr = if ($item.note) { " ($($item.note))" } else { '' }
        Write-Host "[$tag] $($item.platform) - $($item.name)$bundleTag | $priceStr$noteStr"

        $prev = $state[$item.id]
        $prevStatus = if ($prev) { $prev.status } else { $null }
        $prevPrice = if ($prev) { $prev.price } else { $null }

        $reason = $null
        $canNotify = ($item.status -in @('IN_STOCK', 'PREORDER')) -and (-not $item.bundle -or $cfg.settings.notify_bundles)
        $maxPrice = if ($item.category -and $cfg.settings.max_prices.PSObject.Properties[$item.category]) {
            [int]$cfg.settings.max_prices.($item.category)
        } else { $null }
        if ($canNotify -and $maxPrice -and $item.price -and ([int]$item.price -gt $maxPrice)) {
            $canNotify = $false
        }

        if ($canNotify) {
            if ($item.status -eq 'IN_STOCK' -and $cfg.settings.notify_on_in_stock -and $prevStatus -ne 'IN_STOCK') {
                $reason = '現貨開賣'
            } elseif ($item.status -eq 'PREORDER' -and $cfg.settings.notify_on_preorder -and $prevStatus -ne 'PREORDER') {
                $reason = '開放預購'
            } elseif ($cfg.settings.notify_on_price_drop -and $item.status -eq 'IN_STOCK' -and $prevPrice -and $item.price -and ([int]$item.price -lt [int]$prevPrice)) {
                $reason = "現貨降價 ($prevPrice -> $($item.price))"
            }
        }

        if ($reason) {
            $qtyTxt = if ($null -ne $item.qty) { "（庫存：$($item.qty)）" } else { '' }
            $alerts += "【$($item.platform)】$reason`n商品: $($item.name)$bundleTag`n價格: $priceStr$qtyTxt`n連結: $($item.url)"
        }

        if ($item.status -in @('IN_STOCK', 'PREORDER', 'OUT_OF_STOCK')) {
            $state[$item.id] = @{
                status     = $item.status
                price      = $item.price
                updated_at = $item.checked_at
            }
        }
    }

    $nowUnix = [DateTimeOffset]::UtcNow.ToUnixTimeSeconds()
    $hbMin = if ($cfg.settings.heartbeat_interval_minutes) { [int]$cfg.settings.heartbeat_interval_minutes } else { 0 }
    $hbLabel = if ($hbMin -gt 0 -and ($hbMin % 60 -eq 0)) { "$([int]($hbMin / 60)) 小時" } else { "$hbMin 分鐘" }
    $lastHb = if ($state['_meta'] -and $state['_meta'].last_heartbeat_ts) { [long]$state['_meta'].last_heartbeat_ts } else { 0 }
    $shouldHb = ($hbMin -gt 0) -and ($alerts.Count -eq 0) -and (-not $forceNotify) -and (($nowUnix - $lastHb) -ge ($hbMin * 60))

    if ($alerts.Count -gt 0) {
        $msg = "PS5 / GTA6 手把現貨通知！`n`n" + ($alerts -join "`n`n")
        if (Send-Telegram $msg) { $lastHb = $nowUnix }
    } elseif ($forceNotify) {
        $inStock = @($all | Where-Object { $_.status -eq 'IN_STOCK' })
        $eligible = @()
        $filtered = @()
        foreach ($x in $inStock) {
            $skip = $null
            if ($x.bundle -and -not $cfg.settings.notify_bundles) { $skip = '綁片/同捆組' }
            else {
                $mp = if ($x.category -and $cfg.settings.max_prices.PSObject.Properties[$x.category]) { [int]$cfg.settings.max_prices.($x.category) } else { $null }
                if ($mp -and $x.price -and ([int]$x.price -gt $mp)) { $skip = "高於上限 NT`$$mp" }
            }
            $pStr = if ($x.price) { "NT`$$([int]$x.price)" } else { '價格未知' }
            $qStr = if ($null -ne $x.qty) { "（庫存 $($x.qty)）" } else { '' }
            if ($skip) {
                $filtered += "• 【$($x.platform)】$($x.name)`n  $pStr$qStr（已過濾：$skip）`n  $($x.url)"
            } else {
                $eligible += "• 【$($x.platform)】$($x.name)`n  $pStr$qStr`n  $($x.url)"
            }
        }
        $lines = @(
            "PS5 監控測試通知 ($nowStr)",
            "本次巡檢 $($all.Count) 筆（僅通知可買現貨，已開啟每 $hbLabel 報平安）"
        )
        if ($eligible.Count -gt 0) {
            $lines += "`n符合條件的現貨（$($eligible.Count) 筆）："
            $lines += ($eligible | Select-Object -First 8)
        } else {
            $lines += "`n目前尚無符合原價／非綁片條件的現貨（各平台一補貨會立即通知）。"
        }
        if ($filtered.Count -gt 0) {
            $lines += "`n其他平台有貨但已自動過濾（$($filtered.Count) 筆，平常不會吵你）："
            $lines += ($filtered | Select-Object -First 6)
        }
        if (Send-Telegram ($lines -join "`n")) { $lastHb = $nowUnix }
    } elseif ($shouldHb) {
        $okPlats = @($all | Where-Object { $_.status -in @('IN_STOCK', 'PREORDER', 'OUT_OF_STOCK') } | Select-Object -ExpandProperty platform -Unique)
        $blkPlats = @($all | Where-Object { $_.status -eq 'BLOCKED' } | Select-Object -ExpandProperty platform -Unique)
        $hbLines = @(
            "PS5 雲端監控每 $hbLabel 報平安 ($nowStr)",
            "運作正常（共巡檢 $($all.Count) 筆，每 30 秒掃描中）",
            "• 正常抓貨：$($okPlats -join ' / ')"
        )
        if ($blkPlats.Count -gt 0) { $hbLines += "• 防護略過：$($blkPlats -join ' / ')" }
        $hbLines += "• 一有原價現貨會立刻單獨推播！"
        if (Send-Telegram ($hbLines -join "`n")) { $lastHb = $nowUnix }
    }

    $state['_meta'] = @{ last_heartbeat_ts = $lastHb }
    $state | ConvertTo-Json -Depth 5 | Set-Content -Path $StatePath -Encoding UTF8
    New-Item -ItemType Directory -Force -Path $ReportDir | Out-Null
    @{
        checked_at = $nowStr
        count      = $all.Count
        items      = $all
    } | ConvertTo-Json -Depth 6 | Set-Content -Path (Join-Path $ReportDir 'latest_report.json') -Encoding UTF8
}

Load-DotEnv $EnvPath
$cfg = Get-Content $ConfigPath -Raw -Encoding UTF8 | ConvertFrom-Json
$pollSec = if ($Interval -gt 0) { $Interval } elseif ($cfg.settings.poll_interval_seconds) { [int]$cfg.settings.poll_interval_seconds } else { 30 }

if ($Daemon) {
    Write-Host "啟動 Windows 背景常駐監控，每 $pollSec 秒巡檢一次（按 Ctrl+C 停止）..."
    while ($true) {
        Invoke-CheckRound $cfg $false
        Start-Sleep -Seconds $pollSec
    }
} else {
    for ($r = 1; $r -le $Rounds; $r++) {
        if ($Rounds -gt 1) { Write-Host "`n--- 第 $r/$Rounds 輪 ---" }
        Invoke-CheckRound $cfg ($TestNotify.IsPresent -and $r -eq 1)
        if ($r -lt $Rounds) { Start-Sleep -Seconds $pollSec }
    }
}
