import { afterEach, describe, expect, it, vi } from "vitest";

import { imageProvider } from "@/lib/tools/image";
import type { ModelConfig } from "@/types/server";
import type { ToolCallContext } from "@/types/tools";

const ENDPOINT = {
    baseUrl: "https://chain.example",
    apiKey: "key-1",
} as ModelConfig;

function context(endpoint: ModelConfig | null): ToolCallContext {
    return {
        signal: new AbortController().signal,
        locale: "de",
        endpoint,
    };
}

function jsonResponse(body: unknown, status = 200): Response {
    return new Response(JSON.stringify(body), {
        status,
        headers: { "Content-Type": "application/json" },
    });
}

const fetchMock = vi.fn();

afterEach(() => {
    vi.unstubAllGlobals();
    fetchMock.mockReset();
});

describe("imageProvider", () => {
    it("lists the generate_image tool with a required prompt", async () => {
        const tools = await imageProvider.listTools();
        expect(tools).toHaveLength(1);
        expect(tools[0].name).toBe("generate_image");
        expect(tools[0].inputSchema.required).toEqual(["prompt"]);
    });

    it("generates, stores and returns the public link", async () => {
        fetchMock
            .mockResolvedValueOnce(jsonResponse({ data: [{ b64_json: "QUJD" }] }))
            .mockResolvedValueOnce(jsonResponse({ url: "/img/abc.png" }));
        vi.stubGlobal("fetch", fetchMock);

        const result = await imageProvider.callTool(
            "generate_image",
            { prompt: "A lighthouse" },
            context(ENDPOINT),
        );

        expect(result.isError).toBeFalsy();
        expect(result.text).toContain("![generated image](/img/abc.png)");
        const first = fetchMock.mock.calls[0];
        expect(first[0]).toBe("https://chain.example/images/v1/images/generations");
        expect(JSON.parse((first[1] as RequestInit).body as string)).toEqual({
            prompt: "A lighthouse",
            n: 1,
            size: "512x512",
        });
        const second = fetchMock.mock.calls[1];
        expect(second[0]).toBe("https://chain.example/img/store");
        expect((second[1] as RequestInit).headers).toMatchObject({
            Authorization: "Bearer key-1",
        });
        expect(JSON.parse((second[1] as RequestInit).body as string)).toEqual({
            data: "QUJD",
        });
    });

    it("sends an input image and task to the edits endpoint as JSON", async () => {
        fetchMock
            .mockResolvedValueOnce(jsonResponse({ data: [{ b64_json: "QUJD" }] }))
            .mockResolvedValueOnce(jsonResponse({ url: "/img/abc.png" }));
        vi.stubGlobal("fetch", fetchMock);

        const result = await imageProvider.callTool(
            "generate_image",
            { prompt: "More rain", image: { data: "data:image/png;base64,QUJD" } },
            context(ENDPOINT),
        );

        expect(result.isError).toBeFalsy();
        const first = fetchMock.mock.calls[0];
        expect(first[0]).toBe("https://chain.example/images/v1/images/edits");
        const body = JSON.parse((first[1] as RequestInit).body as string);
        expect(body).toEqual({
            image: "QUJD",
            task: "colorize",
            prompt: "More rain",
        });
    });

    it("fails without a configured endpoint", async () => {
        vi.stubGlobal("fetch", fetchMock);
        const result = await imageProvider.callTool(
            "generate_image",
            { prompt: "A lighthouse" },
            context(null),
        );
        expect(result.isError).toBe(true);
        expect(result.text).toContain("endpoint");
        expect(fetchMock).not.toHaveBeenCalled();
    });

    it("rejects an empty prompt", async () => {
        vi.stubGlobal("fetch", fetchMock);
        const result = await imageProvider.callTool(
            "generate_image",
            { prompt: "" },
            context(ENDPOINT),
        );
        expect(result.isError).toBe(true);
        expect(result.text).toContain("Invalid arguments");
    });

    it("reports a failing image service", async () => {
        fetchMock.mockResolvedValueOnce(jsonResponse({ error: {} }, 503));
        vi.stubGlobal("fetch", fetchMock);
        const result = await imageProvider.callTool(
            "generate_image",
            { prompt: "A lighthouse" },
            context(ENDPOINT),
        );
        expect(result.isError).toBe(true);
        expect(result.text).toContain("503");
    });

    it("reports a failing store", async () => {
        fetchMock
            .mockResolvedValueOnce(jsonResponse({ data: [{ b64_json: "QUJD" }] }))
            .mockResolvedValueOnce(jsonResponse({ error: {} }, 401));
        vi.stubGlobal("fetch", fetchMock);
        const result = await imageProvider.callTool(
            "generate_image",
            { prompt: "A lighthouse" },
            context(ENDPOINT),
        );
        expect(result.isError).toBe(true);
        expect(result.text).toContain("401");
    });

    it("rejects unknown tool names", async () => {
        vi.stubGlobal("fetch", fetchMock);
        const result = await imageProvider.callTool("other_tool", {}, context(ENDPOINT));
        expect(result.isError).toBe(true);
    });
});
