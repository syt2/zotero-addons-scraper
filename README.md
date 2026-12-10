# Zotero Addons Scraper
![GitHub Build Status](https://img.shields.io/github/actions/workflow/status/syt2/zotero-addons-scraper/main.yml?logo=githubactions)
![GitHub Last Commit Time](https://img.shields.io/github/last-commit/syt2/zotero-addons-scraper/publish?logo=github)
![jsdelivr hits](https://img.shields.io/jsdelivr/gh/hw/syt2/zotero-addons-scraper?logo=jsdelivr)


This is a script repository for scraping [Zotero](https://www.zotero.org) add-ons, intended for use with [Zotero Addons](https://github.com/syt2/zotero-addons).  
> Switch to `addon-scraper` source in [Zotero Addons](https://github.com/syt2/zotero-addons) to use this repository.

## Workflows
This repository utilizes GitHub Actions workflow for automation. 
including the following steps:
- Retrieve [Zotero](https://www.zotero.org) add-on information specified in [addons](addons) folder
- Parse add-on information into JSON data
- Publish the JSON data to the [`publish`](https://github.com/syt2/zotero-addons-scraper/blob/publish/addon_infos.json) branch and the [latest release](https://github.com/syt2/zotero-addons-scraper/releases/latest)

### Addon info files

- `addon_infos.json` contains every addon release, including multiple Zotero
  versions for the same addon.
- `addon_infos_<zotero-version>.json` contains only addons with a matching
  `targetZoteroVersion`, for example `addon_infos_6.json` or
  `addon_infos_13.json`.

### Generated descriptions and tags

Catalog entries can include `aiSummary.zh` (target 10–80 characters, validated up
to 240) and `aiSummary.en` (target up to 500 characters, validated up to 1500). The original `description` is unchanged. Summaries and
1–2 suggested tags are generated together from the XPI description, GitHub
repository description and a README excerpt. Manual tags take precedence; an
empty add-on file is enough to get automatic tags. The scraper never rewrites
contributed files.

The scraper reuses the PR tag review secrets `AI_REVIEW_BASE_URL`,
`AI_REVIEW_API_KEY` and `AI_REVIEW_MODEL`. With no configuration it still
publishes existing cached results. Each repository's `release_cache` file on
`publish` stores the validated text, suggested tags and latest published XPI
major version, **not** the README. A changed latest XPI major (not a Zotero
version or Git tag change) triggers regeneration. An unrecognized version does
not invalidate a known major. If generation fails, the scraper keeps the
previous result or publishes without AI metadata and retries on the next run.

Single-repository errors do not block catalog updates, while GitHub API
rate-limit exhaustion stops the workflow before publication so partial data
cannot replace the published catalog.

## Contributing
Adding a new add-on entry `{owner}@{repo}` in the [addons](addons) folder.

Optionally, add up to two tags by writing JSON content to the file:
```json
{"tags": ["reader", "utility"]}
```

Available tags:

| Tag | Description |
|---|---|
| `ai` | AI-powered features (summarization, chat, translation via LLM) |
| `metadata` | Metadata retrieval, citation counts, impact factor, formatting |
| `reader` | PDF reading experience, annotation, highlighting |
| `notes` | Note-taking, markdown export, knowledge management |
| `attachment` | File management, attachment organization, OCR |
| `interface` | UI enhancements, themes, column customization |
| `integration` | Integration with external services (Notion, Obsidian, Word, etc.) |
| `utility` | Zotero system tools (automation, deduplication, plugin management) |

## Usage
1. `fork` this repository
2. Enable actions and scheduled workflow in `Actions` page of forked repository
