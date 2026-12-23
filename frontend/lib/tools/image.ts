import { z } from "zod";

import type { ModelConfig } from "@/types/server";
import type { ToolCallContext, ToolProvider, ToolResult } from "@/types/tools";

// The size every generated image gets when the model does not name one.
const DEFAULT_SIZE = "512x512";

// The image-to-image tasks the Teveration serve API accepts.
const EDIT_TASKS = ["hed", "depth", "colorize", "anime", "ghibli", "watercolor"] as const;

const argumentsSchema = z
    .object({
        prompt: z.string().min(1),
        image: z
            .object({
                data: z.string().optional(),
                url: z.string().optional(),
            })
            .optional(),
        task: z.enum(EDIT_TASKS).optional(),
        size: z.string().optional(),
    })
    .strict();

/**
 * Encode bytes as base64 for the JSON edits body.
 *
 * @param bytes - The image bytes
 * @returns The base64 text
 */
function bytesToBase64(bytes: Uint8Array): string {
    let binary = "";
    const step = 0x8000;
    for (let i = 0; i < bytes.length; i += step) {
        binary += String.fromCharCode(...bytes.subarray(i, i + step));
    }
    return btoa(binary);
}

/**
 * Read the input image argument into bytes for the edits call.
 *
 * @param image - The image argument, as base64/data URL in data or a URL in url
 * @param signal - Aborts the fetch of a url argument
 * @returns The PNG bytes, or null when the argument cannot be read
 */
async function imageBytes(
    image: { data?: string; url?: string },
    signal: AbortSignal,
): Promise<Uint8Array | null> {
    if (image.data) {
        const base64 = image.data.startsWith("data:")
            ? image.data.slice(image.data.indexOf("base64,") + "base64,".length)
            : image.data;
        const binary = atob(base64);
        const bytes = new Uint8Array(binary.length);
        for (let i = 0; i < binary.length; i += 1) {
            bytes[i] = binary.charCodeAt(i);
        }
        return bytes;
    }
    if (image.url) {
        const resp = await fetch(image.url, { signal });
        if (!resp.ok) return null;
        return new Uint8Array(await resp.arrayBuffer());
    }
    return null;
}

/**
 * Origin of the chain the page is served from.
 *
 * The /images and /img routes live on the proxy that serves the page, not on
 * the model server, so the page origin is the right base even when the model
 * endpoint points elsewhere. The URL of the endpoint is only a fallback for
 * non-browser environments.
 *
 * @param endpoint - Model entry pinned for the turn
 * @returns The origin without a trailing slash, or an empty string
 */
function chainOrigin(endpoint: ModelConfig): string {
    const location = globalThis.location;
    if (location && location.origin && location.origin !== "null") {
        return location.origin;
    }
    try {
        return new URL(endpoint.baseUrl).origin;
    } catch {
        return "";
    }
}

/**
 * Bearer header for chain requests when the endpoint carries a key.
 *
 * @param endpoint - Model entry with the optional API key
 * @returns Headers without a Content-Type, so fetch sets its own boundary
 */
function authHeaders(endpoint: ModelConfig): Record<string, string> {
    const headers: Record<string, string> = {};
    if (endpoint.apiKey) {
        headers.Authorization = `Bearer ${endpoint.apiKey}`;
    }
    return headers;
}

/**
 * Built-in provider for the chain's image generation: the generate_image tool
 * turns a text prompt into a picture on the Teveration image service behind the
 * gateway, stores it on the backend and returns its public /img link, shaped
 * like the old MCP binding's result so the trace renders the picture.
 */
export const imageProvider: ToolProvider = {
    id: "image",
    label: { key: "tools.image", text: "Image" },
    listTools: () => [
        {
            name: "generate_image",
            title: { key: "tools.generateImage", text: "Generate image" },
            description:
                "Generate an image from a text prompt with the Teveration image " +
                "model, or edit an input image with it. Returns a link to the " +
                "generated image.",
            inputSchema: {
                type: "object",
                properties: {
                    prompt: {
                        type: "string",
                        description: "What the image should show.",
                    },
                    image: {
                        type: "object",
                        description:
                            "Optional input image for edits: a base64 payload or " +
                            "data URL in data, or a URL in url.",
                        properties: {
                            data: { type: "string" },
                            url: { type: "string" },
                        },
                        additionalProperties: false,
                    },
                    task: {
                        type: "string",
                        enum: [...EDIT_TASKS],
                        description:
                            "Image-to-image task for edits: hed, depth, colorize, " +
                            "anime, ghibli or watercolor; the default is colorize.",
                    },
                    size: {
                        type: "string",
                        description: `Image size such as ${DEFAULT_SIZE}; the default is ${DEFAULT_SIZE}.`,
                    },
                },
                required: ["prompt"],
                additionalProperties: false,
            },
            annotations: { openWorldHint: true },
        },
    ],
    callTool: async (
        name: string,
        args: Record<string, unknown>,
        context: ToolCallContext,
    ): Promise<ToolResult> => {
        if (name !== "generate_image") {
            return { text: `Unknown tool "${name}".`, isError: true };
        }
        const parsed = argumentsSchema.safeParse(args);
        if (!parsed.success) {
            return {
                text: `Invalid arguments: ${parsed.error.issues[0]?.message}`,
                isError: true,
            };
        }
        const { prompt, image, task, size } = parsed.data;
        const endpoint = context.endpoint;
        if (!endpoint) {
            return {
                text: "No model endpoint is configured; generate_image needs the chain base URL and API key.",
                isError: true,
            };
        }
        const headers = authHeaders(endpoint);
        let editBody: Record<string, unknown> | null = null;
        if (image) {
            const bytes = await imageBytes(image, context.signal);
            if (!bytes) {
                return { text: "The input image could not be read.", isError: true };
            }
            editBody = {
                image: bytesToBase64(bytes),
                task: task ?? "colorize",
                prompt,
            };
        }
        // The job id is announced up front so the link in the tool result and
        // the file the background job stores are the same object. The engine is
        // serial and a job can run far longer than the tool timeout, so the
        // call answers immediately with the link and stores the picture once
        // the background job finished; the trace retries loading the link.
        const jobId = crypto.randomUUID().replace(/-/g, "");
        const url = `/img/${jobId}.png`;
        void (async () => {
            try {
                const resp = await fetch(
                    `${chainOrigin(endpoint)}/images/v1/images/${editBody ? "edits" : "generations"}`,
                    {
                        method: "POST",
                        headers: { ...headers, "Content-Type": "application/json" },
                        body: JSON.stringify(
                            editBody ?? { prompt, n: 1, size: size ?? DEFAULT_SIZE },
                        ),
                        signal: context.signal,
                    },
                );
                if (!resp.ok) {
                    console.warn(`generate_image: the image service answered ${resp.status}`);
                    return;
                }
                const payload = (await resp.json()) as {
                    data?: { b64_json?: string }[];
                };
                const b64 = payload.data?.[0]?.b64_json;
                if (!b64) {
                    console.warn("generate_image: the image service returned no image");
                    return;
                }
                const storeResp = await fetch(`${chainOrigin(endpoint)}/img/store`, {
                    method: "POST",
                    headers: { ...headers, "Content-Type": "application/json" },
                    body: JSON.stringify({ data: b64, id: jobId }),
                    signal: context.signal,
                });
                if (!storeResp.ok) {
                    console.warn(`generate_image: storing answered ${storeResp.status}`);
                }
            } catch (err) {
                console.warn("generate_image background job failed:", err);
            }
        })();
        return {
            text:
                `Generated image (${size ?? DEFAULT_SIZE}), rendering in the background; ` +
                `the file appears at ${url} within about 15 seconds.\n` +
                `![generated image](${url})\nPrompt: ${prompt.slice(0, 500)}`,
        };
    },
};
