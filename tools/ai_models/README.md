# AI model defaults

`/ai-models.json` is published at <https://gityeop.github.io/OnText-Updates/ai-models.json>. OnText downloads it
about once a day to learn which model to use by default for each AI provider and which models have been shut down.

`update_ai_models.py` rebuilds the file from the OpenAI, Anthropic and Google deprecation pages. The
`Update AI models` workflow runs it every day and commits the file when it changed. When a page cannot be read or
parsed the file is left unchanged and the workflow opens one issue, `AI model list update failed`.

Run the tests, which use copies of the three pages saved in `fixtures/` (`google_html.md` is the
Google page after its tables became HTML):

```sh
python3 -m unittest discover -s tools/ai_models -v
```

To set a default by hand, edit `defaults` in `ai-models.json` and commit. The updater keeps a default until its
provider's page lists it as retiring.
