# Add a German locale (`de`)

## What

Adds German as a third UI locale. Five files, 7 changed lines plus the catalog:

```
messages/de.json     new, 876 keys (same key set as en.json / fr.json)
types/settings.ts    +1     LOCALES gains { id: "de", label: "Deutsch" }
lib/i18n.ts          +4 -2  import the catalog, widen the Locale union, CORE_MESSAGES, catalogFor()
types/plugin.ts      +1 -1  PluginMessages record widened, otherwise catalogFor() stops type-checking
lib/url.ts           +1 -1  embed `lang` allowlist accepts "de"
```

`de` is appended to `LOCALES`, so `LOCALES[0]` and therefore `FALLBACK_LOCALE`
stay `fr`. Nothing about the existing `fr`/`en` behaviour changes.

`types/plugin.ts` is not decoration: `catalogFor()` indexes
`plugin.messages` with the `Locale` type, so widening `Locale` without widening
that `Record` breaks the TypeScript build.

## Why

German-speaking users land on the French UI today: `hydrateLocale()` resolves a
stored `lc:locale`, else `navigator.language.slice(0, 2)`, else
`FALLBACK_LOCALE` — and a German browser produces `"de"`, which is not a known
locale, so the fallback kicks in. A German visitor never sees a language they
chose.

### Does this change anyone's default language?

No. `FALLBACK_LOCALE` is `LOCALES[0].id` and `de` is appended at the end, so the
fallback stays `fr`. No store default, no setting and no detection order is
touched. The single behaviour change is the intended one: a browser reporting
`de` now matches a known locale instead of falling through to `fr`, so German
visitors get German without configuring anything. Visitors with other browser
languages still land on `fr`, exactly as before.

The language picker simply lists one more entry, shown last
(`Francais, English, Deutsch`) because that is the declaration order of `LOCALES`.

## About the catalog

`messages/de.json` was produced with a local model rather than by hand, and I
want to be explicit about that so you can judge it:

- Source: `messages/en.json`, translated in batches at temperature 0.
- A terminology list was enforced for the recurring UI words (chat, message,
  attachment, settings, model, context, tool, skin, theme, summary, reasoning…)
  so the same concept is named the same way everywhere.
- Every line was validated programmatically before it was accepted: identical
  `{placeholder}` sets, identical ICU `plural` / `select` / `number` forms, the
  same number of `#` signs, no value left empty, no key dropped. Keys that failed
  after retries kept the English source instead of shipping something broken.
- Placeholders such as `{name}`, `{total}`, `{count}` and the next-intl rich-text
  tags are untouched.
- Technical terms are intentionally left in English where French does the same
  (`Soft`, `Flat`, `Map-reduce`, `Streaming`, `Transport`, `MCP`, `Markdown`,
  `Sampling`, `Top K`, `Top P`, `Min P`, `Auto`, `Format`, `config.json`).

It reads naturally in the places I checked, but a native speaker should still
look over it. If you disagree with a term (for example `Werkzeug` versus `Tool`
for the tools section, or `Stueckelung` versus `Chunking`), say the word and I
will re-run the affected keys and push a fix.

## Testing

- `npm run build` (Next.js 16, type-checked) succeeds and produces the static
  export; the `de` catalog is bundled (`messages/de.json` is imported by
  `lib/i18n.ts`).
- `node -e` replay of `modelSchema` over a config that selects `de`: the entry
  normalizes and the language switcher lists three languages.
- Verified in a browser against the deployed UI: switching to Deutsch re-renders
  the sidebar, composer placeholders, settings tabs and the model-info rows;
  ICU plurals render with the `#` substituted.

No test files were added — the existing suite has no i18n catalog tests, and the
catalog shape is already enforced by the same `AbstractIntlMessages` typing.

## Notes

- `public/config.json` stays out of this PR (it is gitignored upstream and holds
  per-deployment model entries).
- The deployment side sets the default language through its own config, not
  through this code change; nothing here changes language detection order.
