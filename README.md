# Zotero Addons Scraper

![GitHub Build Status](https://img.shields.io/github/actions/workflow/status/syt2/zotero-addons-scraper/main.yml?logo=githubactions)
![GitHub Last Commit Time](https://img.shields.io/github/last-commit/syt2/zotero-addons-scraper/publish?logo=github)
![jsdelivr hits](https://img.shields.io/jsdelivr/gh/hw/syt2/zotero-addons-scraper?logo=jsdelivr)

Automated scraper for [Zotero](https://www.zotero.org) add-ons, publishing catalog JSON to the [`publish`](https://github.com/syt2/zotero-addons-scraper/blob/publish/addon_infos.json) branch and [latest release](https://github.com/syt2/zotero-addons-scraper/releases/latest) for [Zotero Addons](https://github.com/syt2/zotero-addons).

## Submit an Add-on (Pull Request)

1. Fork this repository and create a file in [`addons/`](addons) named `{owner}@{repo}` (matching `https://github.com/{owner}/{repo}`).
2. Leave the file empty to let the scraper auto-generate tags and descriptions, **or** specify up to 2 tags in JSON:
   ```json
   {"tags": ["reader", "utility"]}
   ```
3. Open a Pull Request to `master`.

- **Renamed or removed repos**: Open a PR to rename or delete the corresponding `addons/{owner}@{repo}` file.
- **Validation**: PRs run automated checks on repository accessibility and tags before merge.

### Available Tags

| Tag | Description |
| --- | --- |
| `ai` | AI-powered features (summarization, chat, translation via LLM) |
| `metadata` | Metadata retrieval, citation counts, impact factor, formatting |
| `reader` | PDF reading experience, annotation, highlighting |
| `notes` | Note-taking, markdown export, knowledge management |
| `attachment` | File management, attachment organization, OCR |
| `interface` | UI enhancements, themes, column customization |
| `integration` | Integration with external services (Notion, Obsidian, Word, etc.) |
| `utility` | Zotero system tools (automation, deduplication, plugin management) |

## Self-Hosting

1. Fork this repository.
2. Enable GitHub Actions and the scheduled workflow on the **Actions** tab.
