"use client";

import { useTranslations } from "next-intl";
import { type ComponentProps, memo, useEffect, useMemo, useRef, useState } from "react";
import ReactMarkdown from "react-markdown";
import rehypeHighlight from "rehype-highlight";
import rehypeKatex, { type Options as KatexOptions } from "rehype-katex";
import remarkGfm from "remark-gfm";
import remarkMath from "remark-math";

import { CodeBlock } from "@/components/markdown/CodeBlock";
import { normalizeMathDelimiters } from "@/lib/ui/math";

const REMARK_PLUGINS = [remarkGfm, remarkMath];

// KaTeX draws accented letters correctly, so its LaTeX-compatibility warning is noise for French formulas
const KATEX_OPTIONS: KatexOptions = {
    strict: (code) => (code === "unicodeTextInMathMode" ? "ignore" : "warn"),
};

const REHYPE_PLUGINS: ComponentProps<typeof ReactMarkdown>["rehypePlugins"] = [
    rehypeHighlight,
    [rehypeKatex, KATEX_OPTIONS],
];

const COMPONENTS = {
    pre: CodeBlock,
    a: (props: React.ComponentProps<"a">) => (
        <a {...props} target="_blank" rel="noopener noreferrer" />
    ),
};

/**
 * An image a tool result could have steered the model into writing would load
 * from a URL of someone else's choosing as soon as it renders, which leaks
 * whatever the URL carries. In untrusted text it is shown as a link instead.
 *
 * @param src - Image address
 */
// The background image job may still be writing the file, so a miss retries
// with growing delays behind a shimmer pill until the picture lands inline.
// The last delay repeats, so a slow generation still shows up on its own.
const IMG_RETRY_DELAYS_MS = [3000, 5000, 10000, 20000, 30000];
const IMG_MAX_ATTEMPTS = 20;

function PendingImage({ url }: { url: string }) {
    const t = useTranslations("chat");
    const [attempt, setAttempt] = useState(0);
    const [failed, setFailed] = useState(false);
    const timer = useRef<ReturnType<typeof setTimeout> | null>(null);
    useEffect(
        () => () => {
            if (timer.current !== null) clearTimeout(timer.current);
        },
        [],
    );
    if (attempt >= IMG_MAX_ATTEMPTS) {
        return (
            <a href={url} target="_blank" rel="noopener noreferrer">
                {t("imageBlocked", { url })}
            </a>
        );
    }
    return (
        <span className="aib-img-pending">
            <img
                key={attempt}
                // Eager on purpose: the user is waiting for this picture, and
                // a lazy, display:none image is never fetched at all. The
                // cache-buster forces a fresh request per attempt so a
                // cached 404 cannot suppress the retry.
                src={attempt === 0 ? url : `${url}?v=${attempt}`}
                alt="generated image"
                className={failed ? "opacity-0" : undefined}
                onLoad={() => setFailed(false)}
                onError={() => {
                    if (timer.current !== null) return;
                    setFailed(true);
                    timer.current = setTimeout(() => {
                        timer.current = null;
                        setAttempt((current) => current + 1);
                    }, IMG_RETRY_DELAYS_MS[Math.min(attempt, IMG_RETRY_DELAYS_MS.length - 1)]);
                }}
            />
            {failed && (
                <span className="aib-img-pending-pill" role="status">
                    {t("imagePending")}
                </span>
            )}
        </span>
    );
}

function BlockedImage({ src }: { src?: string | Blob }) {
    const t = useTranslations("chat");
    const url = typeof src === "string" ? src : "";
    // The image store on this origin is ours: generated images from /img/
    // render inline even in untrusted tool results, remote images stay links.
    if (url.startsWith("/img/")) {
        return <PendingImage url={url} />;
    }
    return (
        <a href={url} target="_blank" rel="noopener noreferrer">
            {t("imageBlocked", { url })}
        </a>
    );
}

const UNTRUSTED_COMPONENTS = {
    ...COMPONENTS,
    img: (props: React.ComponentProps<"img">) => <BlockedImage src={props.src} />,
};

/**
 * Memoized GitHub-flavored markdown renderer with syntax highlighting and
 * KaTeX math, styled through the .chat-markdown rules and the KaTeX stylesheet,
 * both in globals.css. Bracket delimiters (`\[ ... \]`, `\( ... \)`) are
 * normalized to dollar delimiters first.
 *
 * @param content - Markdown source
 * @param untrusted - The text was written after a tool result: remote images are not loaded
 */
export const MarkdownRenderer = memo(function MarkdownRenderer({
    content,
    untrusted = false,
}: {
    content: string;
    untrusted?: boolean;
}) {
    const source = useMemo(() => normalizeMathDelimiters(content), [content]);
    return (
        <div className="chat-markdown">
            <ReactMarkdown
                remarkPlugins={REMARK_PLUGINS}
                rehypePlugins={REHYPE_PLUGINS}
                components={untrusted ? UNTRUSTED_COMPONENTS : COMPONENTS}
            >
                {source}
            </ReactMarkdown>
        </div>
    );
});
