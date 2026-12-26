# Meeting notes with local models

`notes.py` turns a recording into notes that link to the time in the transcript. It uses an Atlas speech-to-text provider and a local model behind LiteLLM, and only the Python standard library. Measured results and limits are in [the evaluation](../../docs/research/evaluations/meeting-notes-recipe.md).

**Consent.** Record people only when every speaker has agreed. Never commit a recording, a transcript or notes. `fixture-script.txt` is an invented dialogue that you can read aloud for a test.

```bash
./start.sh endpoints export                         # prints the ports
export STT_BASE_URL=http://localhost:<SPEACHES_PORT>/v1 STT_API_KEY=...
export LITELLM_BASE_URL=http://localhost:<LITELLM_PORT>/v1 LITELLM_API_KEY=...
export SUMMARY_MODEL=ollama/qwen3.8:latest

python3 notes.py transcribe --workdir ./work --audio meeting.wav
python3 notes.py summarize  --workdir ./work
python3 notes.py cleanup    --workdir ./work
```

| Variable | Meaning |
|---|---|
| `STT_BASE_URL`, `STT_API_KEY` | The speech server. It must return `segments` for `verbose_json`. |
| `STT_MODEL` | Default `whisper-1`. Speaches answers 404 for a model that is not in its cache. |
| `SUMMARY_MODEL` | A LiteLLM model name. **A cloud model sends the whole transcript to that provider.** |

- **Notes** have the form `- [hh:mm:ss] <text> (transcript|inference)`. A note whose time matches no transcript line is dropped and printed.
- **`cleanup`** removes the audio copy, the transcript, the notes and any `embeddings.*` file from the workdir. It lists every file it removed and every file it kept. Your original recording is not touched.
- **Memory.** The recipe does not write to Atlas memory.
- **Check who does what.** There are no speaker labels, so the model can give an action to the wrong person.
