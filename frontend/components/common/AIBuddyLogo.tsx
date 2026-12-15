"use client";

import { useId } from "react";

/*
 * Geometry of the operator-provided AI-Buddy logo, taken verbatim from
 * website/src/assets/aibuddy-icon.svg (two overlapping speech bubbles plus
 * the face group). Colors are derived from the active HyoAI design tokens
 * with exactly the same expressions as the website build (website/build.py,
 * logo_svg): large bubble --primary, front bubble a 55% primary tint, the
 * intersection a 22% tint, the face --foreground. No separate palette, no
 * theme listeners and no storage access: the CSS variables restyle the logo
 * immediately whenever a skin or mode changes.
 */
const BUBBLE_LARGE =
    "M126 15 C64 8 15 48 15 108 C15 135 26 156 40 170 L30 198 Q28 207 38 203 L72 187 C91 195 113 198 135 192 C187 179 211 137 204 91 C198 48 169 20 126 15Z";
const BUBBLE_SMALL =
    "M146 76 C205 67 243 104 243 157 C243 183 232 202 218 216 L223 240 Q224 247 215 243 L185 229 C164 238 139 240 115 232 C67 216 48 180 55 140 C62 102 98 82 146 76Z";
const EYES = [
    { cx: 110, cy: 124, r: 9 },
    { cx: 154, cy: 124, r: 9 },
];
const SMILE =
    "M102 145 Q132 149 162 145 Q166 145 165 151 C161 190 104 190 99 151 Q98 145 102 145Z";
const FACE_TRANSFORM = "rotate(-10 132 140)";

const FILL_LARGE = "var(--primary)";
const FILL_SMALL = "color-mix(in oklab, var(--primary) 55%, var(--background))";
const FILL_OVERLAP = "color-mix(in oklab, var(--primary) 22%, var(--background))";
const FILL_FACE = "var(--foreground)";

export function AIBuddyLogo({ className }: { className?: string }) {
    // useId yields per-instance unique ids; only alphanumerics are kept so
    // the ids stay safe inside href="#..." and url(#...) references.
    const uid = useId().replace(/[^A-Za-z0-9]/g, "");
    const idLarge = `ab-logo-large-${uid}`;
    const idSmall = `ab-logo-small-${uid}`;
    const idOverlap = `ab-logo-overlap-${uid}`;

    return (
        <svg
            className={className ? `size-24 ${className}` : "size-24"}
            viewBox="0 0 256 256"
            role="img"
            aria-label="AI-Buddy"
            xmlns="http://www.w3.org/2000/svg"
        >
            <defs>
                <path id={idLarge} d={BUBBLE_LARGE} />
                <path id={idSmall} d={BUBBLE_SMALL} />
                <clipPath id={idOverlap}>
                    <use href={`#${idLarge}`} />
                </clipPath>
            </defs>
            <use href={`#${idLarge}`} fill={FILL_LARGE} />
            <use href={`#${idSmall}`} fill={FILL_SMALL} />
            <use href={`#${idSmall}`} clipPath={`url(#${idOverlap})`} fill={FILL_OVERLAP} />
            <g fill={FILL_FACE} transform={FACE_TRANSFORM}>
                {EYES.map((eye) => (
                    <circle key={`${eye.cx}`} cx={eye.cx} cy={eye.cy} r={eye.r} />
                ))}
                <path d={SMILE} />
            </g>
        </svg>
    );
}