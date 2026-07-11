// components/QRModal.tsx — M1 (UX.md "M1 - QR modal": "Centered modal:
// proxy remark as title, large QR of the full URI, the URI in monospace
// beneath it, [Copy URI] button. Esc / click-outside / x closes. Eye: the
// QR."). Opened from RowActions' QR action (ARCH §5); `raw_uri` comes
// straight off the already-fetched proxy row (ARCH §4: "so the frontend
// builds QR ... without a round-trip" — no fetch in this file either way,
// CONVENTIONS.md).
//
// QR rendering: no QR library existed in this repo and `package.json`
// isn't a T21 file, but a modal whose entire job is "show a scannable
// code" can't skip real QR encoding without risking an AC that *looks*
// done but silently fails to scan — `qrcode-generator` (zero runtime
// dependencies, MIT) was added for exactly this: it only computes the
// module matrix (`isDark(row, col)`), the actual SVG painting below is
// this file's own code, matching DESIGN.md's dark/light token system
// instead of the library's own (irrelevant, unused) renderers.

import { useEffect, useRef } from "react";
import qrcode from "qrcode-generator";

import type { Proxy } from "@/lib/api";

interface QRModalProps {
  proxy: Proxy;
  onClose: () => void;
  onCopy: (proxy: Proxy) => void;
}

const QR_SIZE = 224; // px — the modal's rendered QR square (SVG viewBox / display size).
const QUIET_ZONE_MODULES = 2; // modules of light margin around the code (standard minimum is 4; DESIGN's modal already frames it, so 2 is enough to stay scannable without excess chrome).

/** Type 0 = automatic sizing (fits `raw_uri`'s length), 'M' = 15% error
 * correction — high enough that a phone camera scanning off a screen at a
 * slight angle still decodes, without inflating the module count (and
 * thus module size / scan distance) 'H' would cost. */
function buildModuleMatrix(text: string): boolean[][] {
  const qr = qrcode(0, "M");
  qr.addData(text);
  qr.make();
  const count = qr.getModuleCount();
  const matrix: boolean[][] = [];
  for (let row = 0; row < count; row++) {
    const rowModules: boolean[] = [];
    for (let col = 0; col < count; col++) {
      rowModules.push(qr.isDark(row, col));
    }
    matrix.push(rowModules);
  }
  return matrix;
}

/** A finder-pattern's 7x7 footprint sits at `(top, left)` in module
 * coordinates. `isFinderPattern` lets the module loop below skip those 49
 * cells (rendered instead as the three concentric rounded squares
 * DESIGN.md §4 calls "the QR corner marks" — the one shape besides status
 * dots allowed to be fully round). The ring structure (dark 7x7 / light
 * 5x5 / dark 3x3) is what `isDark()` already encodes for every real QR
 * code, so drawing it as three rounded rects instead of 49 tiny squares
 * changes only the corner radius, never the finder pattern's actual
 * silhouette a scanner locks onto.
 */
function isFinderPattern(row: number, col: number, moduleCount: number): boolean {
  const inTopLeft = row < 7 && col < 7;
  const inTopRight = row < 7 && col >= moduleCount - 7;
  const inBottomLeft = row >= moduleCount - 7 && col < 7;
  return inTopLeft || inTopRight || inBottomLeft;
}

function FinderMark(props: { top: number; left: number; cell: number }) {
  const { top, left, cell } = props;
  const outer = 7 * cell;
  const middle = 5 * cell;
  const inner = 3 * cell;
  return (
    <g>
      <rect x={left} y={top} width={outer} height={outer} rx={cell * 1.5} className="fill-foreground" />
      <rect
        x={left + cell}
        y={top + cell}
        width={middle}
        height={middle}
        rx={cell}
        className="fill-surface-raised"
      />
      <rect
        x={left + cell * 2}
        y={top + cell * 2}
        width={inner}
        height={inner}
        rx={cell * 0.75}
        className="fill-foreground"
      />
    </g>
  );
}

function QrSvg(props: { text: string }) {
  const matrix = buildModuleMatrix(props.text);
  const moduleCount = matrix.length;
  const cell = QR_SIZE / (moduleCount + QUIET_ZONE_MODULES * 2);
  const offset = QUIET_ZONE_MODULES * cell;

  const finderOrigins = [
    { top: 0, left: 0 },
    { top: 0, left: moduleCount - 7 },
    { top: moduleCount - 7, left: 0 },
  ];

  const modules: { x: number; y: number }[] = [];
  for (let row = 0; row < moduleCount; row++) {
    for (let col = 0; col < moduleCount; col++) {
      if (!matrix[row][col]) continue;
      if (isFinderPattern(row, col, moduleCount)) continue;
      modules.push({ x: col, y: row });
    }
  }

  return (
    <svg
      role="img"
      aria-label="Scannable QR code for this proxy's URI"
      viewBox={`0 0 ${QR_SIZE} ${QR_SIZE}`}
      width={QR_SIZE}
      height={QR_SIZE}
      className="rounded-sm bg-surface-raised"
    >
      {modules.map((m) => (
        <rect
          key={`${m.x}-${m.y}`}
          x={offset + m.x * cell}
          y={offset + m.y * cell}
          width={cell}
          height={cell}
          className="fill-foreground"
        />
      ))}
      {finderOrigins.map((origin) => (
        <FinderMark
          key={`${origin.top}-${origin.left}`}
          top={offset + origin.top * cell}
          left={offset + origin.left * cell}
          cell={cell}
        />
      ))}
    </svg>
  );
}

const GHOST_BUTTON =
  "inline-flex h-touch items-center justify-center gap-2 rounded-md border border-border bg-transparent px-4 text-label text-foreground transition-colors duration-fast hover:bg-surface-overlay focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-focus-ring focus-visible:ring-offset-2 focus-visible:ring-offset-surface-raised active:scale-[0.98]";

export default function QRModal(props: QRModalProps) {
  const { proxy } = props;
  const dialogRef = useRef<HTMLDivElement>(null);
  const closeButtonRef = useRef<HTMLButtonElement>(null);

  // DESIGN.md M1: "Esc / click-outside / x closes."
  const onClose = props.onClose;
  useEffect(() => {
    function handleKeyDown(e: KeyboardEvent) {
      if (e.key === "Escape") onClose();
    }
    document.addEventListener("keydown", handleKeyDown);
    return () => document.removeEventListener("keydown", handleKeyDown);
  }, [onClose]);

  useEffect(() => {
    closeButtonRef.current?.focus();
  }, []);

  function handleScrimPointerDown(e: React.PointerEvent<HTMLDivElement>) {
    if (e.target === e.currentTarget) props.onClose();
  }

  const title = proxy.remark ?? `${proxy.address}:${proxy.port}`;

  return (
    <div
      onPointerDown={handleScrimPointerDown}
      className="fixed inset-0 z-20 flex items-center justify-center bg-scrim p-4 duration-modal motion-safe:animate-in motion-safe:fade-in"
    >
      <div
        ref={dialogRef}
        role="dialog"
        aria-modal="true"
        aria-labelledby="qr-modal-title"
        className="flex w-full max-w-measure-form flex-col items-center gap-4 rounded-lg border border-border bg-surface-raised p-6 shadow-modal duration-modal motion-safe:animate-in motion-safe:zoom-in-95"
      >
        <div className="flex w-full items-center justify-between gap-2">
          <h2 id="qr-modal-title" className="truncate text-title text-foreground">
            {title}
          </h2>
          <button
            ref={closeButtonRef}
            type="button"
            aria-label="Close"
            onClick={props.onClose}
            className="inline-flex h-touch w-touch shrink-0 items-center justify-center rounded-sm text-muted-foreground transition-colors duration-fast hover:bg-surface-overlay hover:text-foreground focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-focus-ring focus-visible:ring-offset-2 focus-visible:ring-offset-surface-raised"
          >
            <span aria-hidden="true">×</span>
          </button>
        </div>

        <QrSvg text={proxy.raw_uri} />

        <p className="w-full break-all rounded-sm border border-border bg-surface px-3 py-2 text-center font-mono text-data-mono tabular-nums text-muted-foreground">
          {proxy.raw_uri}
        </p>

        <button type="button" className={GHOST_BUTTON} onClick={() => props.onCopy(proxy)}>
          Copy URI
        </button>
      </div>
    </div>
  );
}
