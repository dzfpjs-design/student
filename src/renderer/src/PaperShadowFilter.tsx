import { paperShadowLift, type PaperReading } from './documentCameraExposure'

// Targets at evenly spaced input intensities. Preserve black strokes and
// leave enough distinct levels above paper white for faint pencil marks.
const target = [0, 14, 30, 53, 83, 115, 148, 172, 193, 206, 217, 225, 232, 238, 243, 249, 255]

/** A monotone display curve. Black ink and white remain anchored. The camera
 * pixels used for metering, handwriting comparison and OCR are unchanged. */
export function PaperShadowFilter({ id, reading }: { id: string; reading?: PaperReading }) {
  const lift = paperShadowLift(reading)
  const curve = target.map((v,i) => (lift * v / 255 + (1 - lift) * i / (target.length - 1)).toFixed(5)).join(' ')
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
