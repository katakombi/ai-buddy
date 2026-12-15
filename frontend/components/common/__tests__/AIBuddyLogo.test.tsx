import { readFileSync } from "node:fs";
import { fileURLToPath } from "node:url";

import { renderToStaticMarkup } from "react-dom/server";
import { describe, expect, it } from "vitest";

import { AIBuddyLogo } from "@/components/common/AIBuddyLogo";

// The operator-provided source geometry the component must reproduce verbatim.
const SOURCE_SVG = readFileSync(
    fileURLToPath(new URL("../../../../website/src/assets/aibuddy-icon.svg", import.meta.url)),
    "utf-8",
);

function sourceGeometry() {
    const defsPaths = [...SOURCE_SVG.matchAll(/<path id="\w+" d="([^"]+)"/g)].map((m) => m[1]);
    const circles = [...SOURCE_SVG.matchAll(/<circle cx="(\d+)" cy="(\d+)" r="(\d+)"/g)].map(
        (m) => ({ cx: Number(m[1]), cy: Number(m[2]), r: Number(m[3]) }),
    );
    const face = SOURCE_SVG.match(/<g fill="[^"]+" transform="([^"]+)"/);
    const smile = SOURCE_SVG.match(/<path d="(M102[^"]+)"/);
    return { paths: defsPaths, circles, transform: face ? face[1] : null, smile: smile ? smile[1] : null };
}

// All ids defined and all references used inside one rendered markup.
function idSets(html: string) {
    const defined = [...html.matchAll(/ id="([^"]+)"/g)].map((m) => m[1]);
    const referenced = [
        ...[...html.matchAll(/href="#([^"]+)"/g)].map((m) => m[1]),
        ...[...html.matchAll(/url\(#([^)]+)\)/g)].map((m) => m[1]),
    ];
    return { defined, referenced };
}

describe("AIBuddyLogo", () => {
    it("renders unique internal ids per instance and resolves every reference", () => {
        // both instances inside one render, like two logos on one page
        const html = renderToStaticMarkup(
            <>
                <AIBuddyLogo />
                <AIBuddyLogo />
            </>,
        );
        const svgs = html.split("<svg").slice(1);
        expect(svgs).toHaveLength(2);
        const sets = svgs.map(idSets);
        const [a, b] = sets;
        expect(a.defined.length).toBeGreaterThan(0);
        expect(b.defined.length).toBeGreaterThan(0);
        // ids of different instances never collide
        expect(a.defined.filter((id) => b.defined.includes(id))).toEqual([]);
        // every reference inside each instance resolves within that instance
        for (const set of sets) {
            expect(set.referenced.filter((ref) => !set.defined.includes(ref))).toEqual([]);
        }
    });

    it("derives all colors from the active HyoAI design tokens", () => {
        const html = renderToStaticMarkup(<AIBuddyLogo />);
        expect(html).toContain('fill="var(--primary)"');
        expect(html).toContain("color-mix(in oklab, var(--primary) 55%, var(--background))");
        expect(html).toContain("color-mix(in oklab, var(--primary) 22%, var(--background))");
        expect(html).toContain('fill="var(--foreground)"');
        // no hardcoded palette colors anywhere in the logo
        expect(html).not.toMatch(/#[0-9a-fA-F]{3,8}\b/);
    });

    it("reproduces the source SVG geometry verbatim", () => {
        const geo = sourceGeometry();
        const html = renderToStaticMarkup(<AIBuddyLogo />);
        expect(geo.paths).toHaveLength(2);
        expect(geo.circles).toHaveLength(2);
        expect(html).toContain(`d="${geo.paths[0]}"`);
        expect(html).toContain(`d="${geo.paths[1]}"`);
        for (const circle of geo.circles) {
            expect(html).toContain(
                `<circle cx="${circle.cx}" cy="${circle.cy}" r="${circle.r}"`,
            );
        }
        expect(html).toContain(`transform="${geo.transform}"`);
        expect(html).toContain(`d="${geo.smile}"`);
    });

    it("is an accessible 96px image without extra wordmark", () => {
        const html = renderToStaticMarkup(<AIBuddyLogo />);
        expect(html).toContain('role="img"');
        expect(html).toContain('aria-label="AI-Buddy"');
        expect(html).toContain('class="size-24"');
        // no text nodes: the logo carries no wordmark of its own
        expect(html).not.toMatch(/<text[\s>]/);
    });
});