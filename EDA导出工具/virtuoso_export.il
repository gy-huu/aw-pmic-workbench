; AW PMIC | Virtuoso IC6.1.8 / IC23.1 / IC26.1, classic SKILL (also dbAccess).
; Start in a UTF-8 locale with an independent, private export directory.
; Only NEW .json output files are accepted. No edit window or display required.
; CIW: awExportDesign("myLib" "buck" "review.json" ?keepLayers '("M1" "M2"))
; Batch: AW_BATCH=1 AW_LIB=myLib AW_CELL=buck AW_OUT_JSON=review.json dbAccess -load virtuoso_export.il
; Auto-export and exit require AW_BATCH=1 or confirmed headless mode. Leave AW_BATCH unset in the CIW.

procedure(awGeoOpen(lib cell view)
  let((cv)
    cv = dbOpenCellViewByType(lib cell view nil "r")
    unless(cv error("AW: could not read %s/%s/%s\n" lib cell view))
    cv
  )
)

procedure(awGeoReadPath(lib cell view)
  let((obj path)
    obj = ddGetObj(lib cell view nil nil "r")
    when(obj path = ddGetObjReadPath(obj))
    unless(path && path != "" error("AW: no DD read path for %s/%s/%s\n" lib cell view))
    path
  )
)

; SKILL's printed representation is not a JSON string literal. Escape ASCII
; controls, quotes and backslashes explicitly and copy unchanged text in runs.
procedure(awGeoEscapes()
  let((esc ch)
    esc = makeTable('awGeoEsc nil)
    for(i 1 31
      ch = sprintf(nil "%c" intToChar(i))
      esc[ch] = if(i < 16 then
        strcat("\\u000" substring("0123456789abcdef" i + 1 1))
      else
        strcat("\\u001" substring("0123456789abcdef" i - 15 1)))
    )
    esc["\""] = "\\\""
    esc["\\"] = "\\\\"
    esc
  )
)

procedure(awGeoQuote(value esc)
  let((s start parts replacement)
    s = cond((null(value) "") (stringp(value) value)
             (floatp(value) sprintf(nil "%.17g" value)) (t sprintf(nil "%L" value)))
    start = 1
    for(i 1 strlen(s)
      replacement = esc[substring(s i 1)]
      when(replacement
        when(i > start parts = cons(substring(s start i - start) parts))
        parts = cons(replacement parts)
        start = i + 1
      )
    )
    when(parts
      when(start <= strlen(s) parts = cons(substring(s start) parts))
      s = buildString(reverse(parts) "")
    )
    strcat("\"" s "\"")
  )
)

procedure(awGeoSourceText(s limit esc)
  let((byte previous beforePrevious count cut)
    unless(stringp(s) error("AW: expected a text source locator\n"))
    ; Classic SKILL indexes bytes. Count UTF-8 leading bytes only and reject
    ; Unicode Cc, separators and bidi controls U+2028..202E and U+2066..2069.
    count = 0
    for(i 1 strlen(s)
      byte = charToInt(getchar(s i))
      when(byte < 0 byte = byte + 256)
      when(byte < 32 || byte == 127 || (previous == 194 && byte >= 128 && byte <= 159) ||
           (beforePrevious == 226 && previous == 128 && byte >= 168 && byte <= 174) ||
           (beforePrevious == 226 && previous == 129 && byte >= 166 && byte <= 169)
        error("AW: control character in source locator\n"))
      unless(byte >= 128 && byte <= 191 count = count + 1)
      ; Include every continuation byte of the last character before "...".
      when(count == limit - 3 cut = i)
      beforePrevious = previous
      previous = byte
    )
    when(count > limit
      ; Only designPath (512) can be shortened. Keep names and hints strict.
      unless(limit == 512 error("AW: source locator exceeds %d characters\n" limit))
      warn("AW: designPath truncated to %d characters. Verify both original OA paths.\n" limit)
      s = strcat(substring(s 1 cut) "...")
    )
    awGeoQuote(s esc)
  )
)

procedure(awGeoNum(n)
  unless(numberp(n) && abs(n) <= 1.0e12 error("AW: invalid OA coordinate: %L\n" n))
  ; A decimal comma in LC_NUMERIC must not become a JSON separator.
  buildString(parseString(sprintf(nil "%.17g" float(n)) ",") ".")
)

procedure(awGeoBox(bb)
  sprintf(nil "[%s,%s,%s,%s]"
    awGeoNum(xCoord(car(bb))) awGeoNum(yCoord(car(bb)))
    awGeoNum(xCoord(cadr(bb))) awGeoNum(yCoord(cadr(bb))))
)

procedure(awGeoPoint(pt)
  sprintf(nil "[%s,%s]" awGeoNum(xCoord(pt)) awGeoNum(yCoord(pt)))
)

procedure(awGeoNet(obj esc)
  awGeoQuote(when(obj~>net obj~>net~>name) esc)
)

; Prefer explicit instance properties. A headless installation may lack CDF.
; Expressions and engineering suffixes stay literal, never evaluated.
procedure(awGeoParams(port inst esc counts)
  let((keys values cdf key sep)
    keys = '("w" "l" "m" "nf" "fingers" "r" "c" "vdc" "model"
             "mult" "wf" "wt" "res" "cap" "dc" "idc" "value" "ind"
             "v1" "v2" "i1" "i2" "td" "tr" "tf" "pw" "per"
             "acm" "pacmag" "esr" "dcr" "temp")
    values = makeTable('awGeoValues nil)
    when(isCallable('cdfGetInstCDF)
      cdf = car(errset(cdfGetInstCDF(inst) nil)))
    if(cdf then
      foreach(param cdf~>parameters
        when(stringp(param~>name)
          key = lowerCase(param~>name)
          when(member(key keys) values[key] = param~>value)))
    else
      counts['noCDF] = counts['noCDF] + 1
    )
    foreach(prop inst~>prop
      when(stringp(prop~>name)
        key = lowerCase(prop~>name)
        when(member(key keys) && prop~>value != nil values[key] = prop~>value)))
    sep = ""
    fprintf(port "{")
    foreach(k keys
      when(values[k] != nil && values[k] != ""
        fprintf(port "%s\"%s\":%s" sep k awGeoQuote(values[k] esc))
        sep = ","
      )
    )
    fprintf(port "}")
  )
)

; A single anchor per electrical terminal. Take the center of the first
; available physical pin figure and apply rotation, reflection and translation.
procedure(awGeoPin(port inst term name net esc counts)
  let((pt bb center)
    when(term
      foreach(pin term~>pins
        foreach(fig pin~>figs
          when(!pt && fig~>bBox
            bb = fig~>bBox
            center = list((xCoord(car(bb)) + xCoord(cadr(bb))) / 2.0
                          (yCoord(car(bb)) + yCoord(cadr(bb))) / 2.0)
            pt = dbTransformPoint(center inst~>transform)
          )
        )
      )
    )
    fprintf(port "{\"name\":%s,\"net\":%s" awGeoQuote(name esc) net)
    if(pt then
      fprintf(port ",\"x\":%s,\"y\":%s" awGeoNum(xCoord(pt)) awGeoNum(yCoord(pt)))
    else
      counts['unplaced] = counts['unplaced] + 1
    )
    fprintf(port "}")
  )
)

procedure(awGeoInstance(port inst esc counts)
  let((master sep seen)
    master = sprintf(nil "%s/%s/%s" inst~>libName inst~>cellName inst~>viewName)
    fprintf(port "{\"name\":%s,\"master\":%s,\"orient\":%s,\"bbox\":%s,\"params\":"
      awGeoQuote(inst~>name esc) awGeoQuote(master esc)
      awGeoQuote(inst~>orient esc) awGeoBox(inst~>bBox))
    awGeoParams(port inst esc counts)
    fprintf(port ",\"pins\":[")
    sep = ""
    seen = makeTable('awGeoTerms nil)
    foreach(it inst~>instTerms
      fprintf(port "%s" sep)
      awGeoPin(port inst it~>term it~>name awGeoNet(it esc) esc counts)
      seen[it~>name] = t
      sep = ","
    )
    ; Some unconnected terminals have no instTerm. Never substitute a
    ; master-local internal net for an absent top-level net.
    when(inst~>master
      foreach(term inst~>master~>terminals
        unless(seen[term~>name]
          fprintf(port "%s" sep)
          awGeoPin(port inst term term~>name "\"\"" esc counts)
          sep = ","
        )
      )
    )
    fprintf(port "]}")
  )
)

; OA paths give a centerline. Move the first vertex outwards along its
; own segment, skipping coincident vertices. Never change the OA point list.
procedure(awGeoExtendStart(pts ext style width)
  let((amount pt tail dx dy span)
    ; A style change can leave an old beginExt/endExt on the OA object.
    ; Only variable-extension ends use that distance.
    amount = cond(
      (member(style '("varExtend" "varExtendExtend"))
        if(numberp(ext) && ext > 0 then ext else 0))
      (member(style '("extend" "extendExtend" "round" "roundRound" "squareOffset" "octagonEnded"))
        if(numberp(width) && width > 0 then width / 2.0 else 0))
      (t 0))
    when(amount > 0
      pt = car(pts)
      tail = cdr(pts)
      while(tail && equal(car(tail) pt) tail = cdr(tail))
      when(tail
        dx = xCoord(pt) - xCoord(car(tail))
        dy = yCoord(pt) - yCoord(car(tail))
        span = sqrt(dx * dx + dy * dy)
        when(span > 0
          pts = cons(list(xCoord(pt) + amount * dx / span
                          yCoord(pt) + amount * dy / span) tail))
      )
    )
    pts
  )
)

procedure(awGeoPathPoints(shape pts width)
  let((style)
    ; pathSeg ends can have different styles. A varExtend end uses its
    ; explicit distance (including zero), not the default half-width.
    style = shape~>pathStyle
    pts = awGeoExtendStart(pts shape~>beginExt or(shape~>beginStyle style) width)
    reverse(awGeoExtendStart(reverse(pts) shape~>endExt or(shape~>endStyle style) width))
  )
)

; Return t only when a complete shape has been emitted, including its separator.
procedure(awGeoShape(port shape sep esc)
  let((kind pts width valid delim)
    kind = shape~>objType
    cond(
      (kind == "rect" valid = shape~>bBox)
      (kind == "label" valid = shape~>xy && stringp(shape~>theLabel))
      (member(kind '("line" "path" "polygon"))
        pts = shape~>points
        valid = length(pts) >= if(kind == "polygon" then 3 else 2)
        when(kind == "path" width = shape~>width))
      (kind == "pathSeg"
        kind = "path"
        pts = list(shape~>beginPt shape~>endPt)
        valid = car(pts) && cadr(pts)
        width = shape~>width)
    )
    when(valid
      when(kind == "path" pts = awGeoPathPoints(shape pts width))
      fprintf(port "%s{\"type\":\"%s\",\"layer\":%s,\"purpose\":%s,\"net\":%s"
        sep kind awGeoQuote(shape~>layerName esc)
        awGeoQuote(shape~>purpose esc) awGeoNet(shape esc))
      cond(
        (kind == "rect" fprintf(port ",\"bbox\":%s" awGeoBox(shape~>bBox)))
        (kind == "label" fprintf(port ",\"at\":%s,\"text\":%s"
          awGeoPoint(shape~>xy) awGeoQuote(shape~>theLabel esc)))
        (t
          fprintf(port ",\"points\":[")
          delim = ""
          foreach(pt pts
            fprintf(port "%s%s" delim awGeoPoint(pt))
            delim = ","
          )
          fprintf(port "]")
          when(numberp(width) && width > 0
            fprintf(port ",\"width\":%s" awGeoNum(width)))
        )
      )
      fprintf(port "}")
      t
    )
  )
)

; The cut layer may be a name, layer number or technology layer object.
; Custom via definitions need not expose a physical cut layer.
procedure(awGeoViaLayer(cv via def)
  let((cut name)
    cut = or(def~>cutLayer via~>cutLayer)
    name = cond(
      (stringp(cut) cut)
      (fixp(cut) car(errset(techGetLayerName(techGetTechFile(cv) cut) nil)))
      (cut car(errset(cut~>name nil))))
    unless(stringp(name) && name != ""
      name = or(def~>cutLayerName via~>cutLayerName via~>layerName))
    when(stringp(name) && name != "" name)
  )
)

; Native stdVia/customVia objects are separate from cv~>shapes. Use the
; already transformed overall bBox, never claim individual cuts/enclosures.
procedure(awGeoVia(port cv via sep keepLayers esc counts)
  let((bb def name layer valid)
    bb = via~>bBox
    def = via~>viaHeader~>viaDef
    name = or(def~>name via~>viaHeader~>viaDefName via~>viaDefName)
    layer = awGeoViaLayer(cv via def)
    valid = bb && car(bb) && cadr(bb) &&
            xCoord(cadr(bb)) > xCoord(car(bb)) && yCoord(cadr(bb)) > yCoord(car(bb))
    unless(valid && layer
      counts['unresolvedVias] = counts['unresolvedVias] + 1)
    when(!layer && stringp(name) && name != "" layer = strcat("via:" name))
    cond(
      (!valid || !layer counts['unsupported] = counts['unsupported] + 1)
      (keepLayers && !member(layer keepLayers) counts['filtered] = counts['filtered] + 1)
      (counts['shapes] >= counts['limit] counts['clipped] = counts['clipped] + 1)
      (t
        fprintf(port "%s{\"type\":\"rect\",\"layer\":%s,\"purpose\":\"viaBounds\",\"viaDef\":%s,\"net\":%s,\"bbox\":%s}"
          sep awGeoQuote(layer esc) awGeoQuote(name esc) awGeoNet(via esc) awGeoBox(bb))
        counts['shapes] = counts['shapes] + 1
        counts['viaBounds] = counts['viaBounds] + 1
        sep = ",\n")
    )
    sep
  )
)

procedure(awGeoView(port cv kind keepLayers esc counts)
  let((bb unit sep)
    bb = cv~>bBox
    unless(bb && xCoord(cadr(bb)) > xCoord(car(bb)) && yCoord(cadr(bb)) > yCoord(car(bb))
      error("AW: missing or degenerate %s view bounds\n" kind))
    ; Retain native user units. Do not assume all technologies use micrometers.
    when(isCallable('techGetUserUnits)
      unit = car(errset(techGetUserUnits(techGetTechFile(cv) cv~>cellViewType) nil)))
    fprintf(port ",\n\"%s\":{\"bbox\":%s,\"unit\":%s,\"terminals\":["
      kind awGeoBox(bb) awGeoQuote(or(unit "UU") esc))
    sep = ""
    foreach(term cv~>terminals
      fprintf(port "%s{\"name\":%s,\"dir\":%s,\"net\":%s,\"pins\":%d}"
        sep awGeoQuote(term~>name esc) awGeoQuote(term~>direction esc)
        awGeoNet(term esc) length(term~>pins))
      sep = ","
    )
    fprintf(port "],\"instances\":[")
    sep = ""
    foreach(inst cv~>instances
      cond(
        (counts['instances] >= 30000 counts['clipped] = counts['clipped] + 1)
        (null(inst~>bBox) counts['unsupported] = counts['unsupported] + 1)
        (t
          fprintf(port "%s" sep)
          awGeoInstance(port inst esc counts)
          counts['instances] = counts['instances] + 1
          sep = ",\n")
      )
    )
    fprintf(port "],\"shapes\":[")
    sep = ""
    when(kind == "layout"
      foreach(via cv~>vias
        sep = awGeoVia(port cv via sep keepLayers esc counts)))
    foreach(shape cv~>shapes
      cond(
        (keepLayers && !member(shape~>layerName keepLayers)
          counts['filtered] = counts['filtered] + 1)
        (counts['shapes] >= counts['limit] counts['clipped] = counts['clipped] + 1)
        (awGeoShape(port shape sep esc)
          counts['shapes] = counts['shapes] + 1
          sep = ",\n")
        (t counts['unsupported] = counts['unsupported] + 1)
      )
    )
    fprintf(port "]}")
  )
)

procedure(awGeoRequireNew(path dir)
  ; Check directory entries too: a dangling link need not satisfy isFile.
  when(isFile(path) || isDir(path) || member(car(last(parseString(path "/"))) getDirFiles(dir))
    error("AW: output already exists: %s\n" path))
)

procedure(awGeoPublish(tmpFile outFile dir)
  let((lockDir)
    ; Serialize the short check/rename step across concurrent exporters.
    ; A stale lock from a killed process must not be removed by a new writer.
    lockDir = strcat(outFile ".awlock")
    unless(makeDir(lockDir) error("AW: cannot acquire publication lock %s\n" lockDir))
    unwindProtect(
      progn(
        awGeoRequireNew(outFile dir)
        unless(renameFile(tmpFile outFile) error("AW: cannot publish %s\n" outFile))
      )
      unless(deleteDir(lockDir) warn("AW: cannot remove publication lock %s\n" lockDir))
    )
  )
)

procedure(awExportDesign(lib cell outFile @key (schView "schematic") (layView "layout") (keepLayers nil) (maxShapes 28000))
  let((sch lay port esc counts names paths fileName reserved note sourceFields dir tmpFile owned closed)
    unless(schView || layView error("AW: select at least one view\n"))
    unless(fixp(maxShapes) && maxShapes >= 0 error("AW: invalid maxShapes\n"))
    when(stringp(keepLayers) keepLayers = parseString(keepLayers ", \t"))
    unless(stringp(outFile) && strlen(outFile) > 5 &&
           substring(outFile strlen(outFile) - 4) == ".json"
      error("AW: choose a new .json in a private export directory\n"))
    fileName = car(last(parseString(outFile "/")))
    dir = if(strlen(outFile) > strlen(fileName) then
            substring(outFile 1 strlen(outFile) - strlen(fileName)) else "./")
    awGeoRequireNew(outFile dir)
    esc = awGeoEscapes()
    counts = makeTable('awGeoCounts 0)
    reserved = 0
    unwindProtect(
      progn(
        foreach(view list(schView layView)
          when(view
            names = cons(sprintf(nil "%s/%s/%s" lib cell view) names)
            paths = cons(awGeoReadPath(lib cell view) paths)
          )
        )
        sourceFields = sprintf(nil "\"libCellView\":%s,\"designPath\":%s,\"geometryFile\":%s,"
          awGeoSourceText(buildString(reverse(names) " | ") 240 esc)
          awGeoSourceText(buildString(reverse(paths) " | ") 512 esc)
          awGeoSourceText(fileName 240 esc))
        when(schView
          sch = awGeoOpen(lib cell schView)
          reserved = reserved + length(sch~>instances))
        when(layView
          lay = awGeoOpen(lib cell layView)
          reserved = reserved + length(lay~>instances))
        ; Reserve instance slots for BOTH views before streaming any shapes.
        counts['limit] = min(maxShapes max(0 30000 - reserved))
        ; Keep the staging file on the target filesystem even if TMPDIR differs.
        tmpFile = strcat(dir "." car(last(parseString(makeTempFileName("awgeo") "/"))) ".tmp")
        awGeoRequireNew(tmpFile dir)
        port = outfile(tmpFile "w")
        unless(port error("AW: cannot create %s\n" tmpFile))
        owned = t
        fprintf(port "{\"schema\":\"aw.design.geometry.v1\"")
        when(sch awGeoView(port sch "schematic" nil esc counts))
        when(lay awGeoView(port lay "layout" keepLayers esc counts))
        unless(counts['instances] + counts['shapes] > 0
          error("AW: no reviewable instances or shapes; discard incomplete output\n"))
        note = sprintf(nil
          "Top level only; no hierarchy expansion. Filtered=%d clipped=%d unsupported=%d pins without XY=%d instances without CDF=%d via bounds (not cuts)=%d unresolved vias (layer or bounds)=%d."
          counts['filtered] counts['clipped] counts['unsupported] counts['unplaced] counts['noCDF]
          counts['viaBounds] counts['unresolvedVias])
        fprintf(port ",\n\"warnings\":[%s],\"sourceMeta\":{" awGeoQuote(note esc))
        fprintf(port "%s\"verifyHint\":%s}}\n" sourceFields
          awGeoSourceText(strcat(note " Reopen the same OA revision; check units, pins, CDF and omitted geometry.") 500 esc))
        closed = close(port)
        port = nil
        unless(closed error("AW: incomplete export %s\n" tmpFile))
        awGeoPublish(tmpFile outFile dir)
        owned = nil
        printf("AW: %d instances, %d shapes. %s\n" counts['instances] counts['shapes] note)
      )
      unwindProtect(
        unwindProtect(
          when(port close(port))
          when(owned && isFile(tmpFile) deleteFile(tmpFile))
        )
        unwindProtect(when(lay dbClose(lay)) when(sch dbClose(sch)))
      )
    )
    when(fileLength(outFile) > 8388608
      warn("AW: over 8 MiB. Export fewer layers or reduce maxShapes before review.\n"))
    outFile
  )
)

procedure(awExportSchematic(lib cell @optional (view "schematic") (outFile nil))
  awExportDesign(lib cell or(outFile "aw-schematic.geometry.json") ?schView view ?layView nil)
)

procedure(awExportLayout(lib cell @optional (view "layout") (outFile nil) (keepLayers nil) (maxShapes 28000))
  awExportDesign(lib cell or(outFile "aw-layout.geometry.json") ?schView nil ?layView view
                 ?keepLayers keepLayers ?maxShapes maxShapes)
)

; A single "-" suppresses a view. Leaving its variable unset selects its default.
procedure(awGeoBatchView(key fallback)
  let((s)
    s = getShellEnvVar(key)
    cond((!s || s == "" fallback) (s == "-" nil) (t s))
  )
)

if(getShellEnvVar("AW_BATCH") == "1" || (isCallable('hiGraphicMode) && !hiGraphicMode()) then
  let((lib cell outFile layers result)
    lib = getShellEnvVar("AW_LIB")
    cell = getShellEnvVar("AW_CELL")
    outFile = getShellEnvVar("AW_OUT_JSON")
    if(lib && cell && outFile && lib != "" && cell != "" && outFile != "" then
      layers = getShellEnvVar("AW_LAYERS")
      result = errset(
        awExportDesign(lib cell outFile
          ?schView awGeoBatchView("AW_SCH_VIEW" "schematic")
          ?layView awGeoBatchView("AW_LAY_VIEW" "layout")
          ?keepLayers when(layers parseString(layers ", \t")))
        t)
      if(result then exit(0) else exit(1))
    else
      when(getShellEnvVar("AW_BATCH") == "1"
        warn("AW: AW_BATCH=1 requires non-empty AW_LIB, AW_CELL and AW_OUT_JSON\n")
        exit(1)
      )
    )
  )
else
  printf("AW: Call awExportSchematic(...) or awExportLayout(...) here. Set AW_BATCH=1 in a separate batch process to export and exit.\n")
)
