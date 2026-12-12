import { describe, expect, it } from "vitest";

import { resolveLocale } from "../locale";

describe("resolveLocale", () => {
    it("keeps the saved choice over the browser language", () => {
        expect(resolveLocale("en", "fr-FR")).toBe("en");
        expect(resolveLocale("fr", "en-US")).toBe("fr");
    });

    it("follows a browser language that is offered, with or without a region", () => {
        expect(resolveLocale(null, "fr")).toBe("fr");
        expect(resolveLocale(null, "fr-CA")).toBe("fr");
        expect(resolveLocale(null, "en-GB")).toBe("en");
        // German overlay: "de" is an offered locale on top of the upstream set.
        expect(resolveLocale(null, "de")).toBe("de");
        expect(resolveLocale(null, "de-AT")).toBe("de");
    });

    it("falls back to English for a browser language that is not offered", () => {
        // German overlay: "de-CH" is offered here, so the unsupported cases use
        // languages outside the fr/en/de set.
        expect(resolveLocale(null, "es-ES")).toBe("en");
        expect(resolveLocale(null, "zh")).toBe("en");
    });

    it("falls back to English without a browser language", () => {
        expect(resolveLocale(null, "")).toBe("en");
        expect(resolveLocale(undefined, undefined)).toBe("en");
    });

    it("ignores a saved value that is not a locale", () => {
        // German overlay: "de" is a valid saved value here, so the invalid
        // examples use ids outside the fr/en/de set.
        expect(resolveLocale("es", "fr")).toBe("fr");
        expect(resolveLocale("xx", "es")).toBe("en");
    });
});
