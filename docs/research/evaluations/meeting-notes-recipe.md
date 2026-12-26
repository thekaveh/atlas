# Local meeting-to-notes recipe (#1221)

Status: measured on one machine with one synthetic recording, 2026-12-25.

## 1. Question

Can Atlas turn a consented recording into notes that link to the transcript, with local models and no new speech server?

## 2. Setup

- Recipe: `examples/meeting-notes/notes.py`. Speech server: Speaches 0.9.0-rc.3 on the CPU, model `Systran/faster-distil-whisper-large-v3`. Summary: `qwen3.8:latest` on a host Ollama, through LiteLLM.
- Host: Apple M2 Ultra, 192 GB, macOS 27. Other containers and builds ran at the same time, so the times are not a benchmark.
- Recording: 239 seconds. Two macOS voices read `fixture-script.txt`. **Synthetic speech is clean and has no overlap. Expect more errors with real people.** No real voice was recorded.

## 3. Latency and resource cost

| Step | Time | Memory |
|---|---|---|
| Transcribe | 101 s | 5.3 GB in the Speaches container after the run |
| Summarize | 27 s | 19 GB for the model in Ollama |
| First download of the speech model | 41 s | |

## 4. Accuracy

- **Words:** 5 of the first 100 words differ. All five are numbers written as digits, such as "12" for "twelve".
- **Links:** every one of the 31 notes links to a transcript segment. The server returned 9 segments of about 28 seconds, so a link leads to a half-minute and not to a sentence.
- **Wrong owner:** two notes say that Anna books the boat. In the script Ben does. The transcript has no speaker names, so the model guessed.
- **Wrong name:** the speech model heard "Priya" as "Crea" once, and the notes then name both.

## 5. Egress

| Call | Destination |
|---|---|
| Recording | The Speaches container |
| Transcript | LiteLLM, then the model behind `SUMMARY_MODEL`. With a local model it stays on the host. **With a cloud model the whole transcript goes to that provider.** |
| LiteLLM traces | Langfuse in the same stack, when it is enabled. They hold the transcript, and `cleanup` does not remove them. |
| Model download | Hugging Face, once for each speech model |

The offline run with a blocked network is "Not run".

## 6. Diarization

NO-GO here. A follow-up must pass the gates in `docs/research/candidates/whisperx.md` section 2.

## 7. Recommendation

Keep the recipe as an example. Use it for a searchable summary, and check names, numbers and owners against the recording. It is not good enough to assign actions without a review.
