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

    it("answers immediately with the link and stores the job in the background", async () => {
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
        const match = /\/img\/([0-9a-f]{32})\.png/.exec(result.text);
        expect(match).not.toBeNull();
        const jobId = match?.[1];
        expect(result.text).toContain(`![generated image](/img/${jobId}.png)`);
        const first = fetchMock.mock.calls[0];
        expect(first[0]).toBe("https://chain.example/images/v1/images/generations");
        expect(JSON.parse((first[1] as RequestInit).body as string)).toEqual({
            prompt: "A lighthouse",
            n: 1,
            size: "512x512",
        });
        await vi.waitFor(() => expect(fetchMock).toHaveBeenCalledTimes(2));
        const second = fetchMock.mock.calls[1];
        expect(second[0]).toBe("https://chain.example/img/store");
        expect((second[1] as RequestInit).headers).toMatchObject({
            Authorization: "Bearer key-1",
        });
        expect(JSON.parse((second[1] as RequestInit).body as string)).toEqual({
            data: "QUJD",
            id: jobId,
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
        await vi.waitFor(() => expect(fetchMock).toHaveBeenCalledTimes(2));
        const stored = JSON.parse((fetchMock.mock.calls[1][1] as RequestInit).body as string) as {
            data: string;
            id: string;
        };
        expect(stored.data).toBe("QUJD");
        expect(stored.id).toMatch(/^[0-9a-f]{32}$/);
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

    it("keeps the link when the image service fails in the background", async () => {
        const warn = vi.spyOn(console, "warn").mockReturnValue(undefined);
        fetchMock.mockResolvedValueOnce(jsonResponse({ error: {} }, 503));
        vi.stubGlobal("fetch", fetchMock);
        const result = await imageProvider.callTool(
            "generate_image",
            { prompt: "A lighthouse" },
            context(ENDPOINT),
        );
        expect(result.isError).toBeFalsy();
        await new Promise((resolve) => setTimeout(resolve, 0));
        expect(fetchMock).toHaveBeenCalledTimes(1);
        expect(warn).toHaveBeenCalled();
        warn.mockRestore();
    });

    it("keeps the link when the background store fails", async () => {
        const warn = vi.spyOn(console, "warn").mockReturnValue(undefined);
        fetchMock
            .mockResolvedValueOnce(jsonResponse({ data: [{ b64_json: "QUJD" }] }))
            .mockResolvedValueOnce(jsonResponse({ error: {} }, 401));
        vi.stubGlobal("fetch", fetchMock);
        const result = await imageProvider.callTool(
            "generate_image",
            { prompt: "A lighthouse" },
            context(ENDPOINT),
        );
        expect(result.isError).toBeFalsy();
        await vi.waitFor(() => expect(fetchMock).toHaveBeenCalledTimes(2));
        expect(warn).toHaveBeenCalled();
        warn.mockRestore();
    });

    it("rejects unknown tool names", async () => {
        vi.stubGlobal("fetch", fetchMock);
        const result = await imageProvider.callTool("other_tool", {}, context(ENDPOINT));
        expect(result.isError).toBe(true);
    });
});
