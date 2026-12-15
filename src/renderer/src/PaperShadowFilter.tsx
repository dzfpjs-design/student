/** A monotone display curve. Black ink and white remain anchored. The camera
 * pixels used for metering, handwriting comparison and OCR are unchanged. */
export function PaperShadowFilter({ id }: { id: string }) {
  const curve = '0 .14 .32 .48 .62 .74 .84 .92 1'
  return <svg aria-hidden="true" width="0" height="0" style={{ position:'absolute', pointerEvents:'none' }}>
    <defs><filter id={id} colorInterpolationFilters="sRGB" x="0" y="0" width="100%" height="100%">
      <feComponentTransfer>
        <feFuncR type="table" tableValues={curve}/>
        <feFuncG type="table" tableValues={curve}/>
        <feFuncB type="table" tableValues={curve}/>
      </feComponentTransfer>
    </filter></defs>
  </svg>
}
