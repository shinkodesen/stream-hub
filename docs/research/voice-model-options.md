# Making live transcription more accurate for one voice

Research notes, December 2026. Scope: Stream Hub's transcriber (`src/stream_hub/transcription/`), which runs faster-whisper 1.2.1 (`large-v3-turbo`, float16) on an RTX 4080 SUPER (16 GB). It captures one mic on an SSL 2 MKII and has exactly one speaker, the streamer. Only English matters; occasional other-language speech can be ignored.

## TL;DR: ranked recommendation

| Rank | Option | Effort | Expected gain | Notes |
|---|---|---|---|---|
| 1 | **Measure first**: save phrase audio, correct a test set, compute WER | ½ day of code, then about 1 h of correcting | none by itself; it tells you whether everything below helps | Prerequisite for 3 and 4, and for judging 2 |
| 2 | **No-training fixes**: vocabulary `hotwords`, capture path, try `large-v3` | 1 day | Large on names/jargon; small elsewhere | Ship these first |
| 3 | **Parakeet bake-off**: run Parakeet TDT 0.6B v2 over the same test set (ONNX, native Windows) | ½ day once the test set exists | About 1.4 points lower average WER than Whisper large-v3 on public benchmarks; on your voice, unknown until measured | Cheap and decisive; see §4a |
| 4 | **Fine-tune the winner of 3** (LoRA on `large-v3-turbo` on your own corrected audio → CTranslate2, or NeMo fine-tune of Parakeet) | 2 to 4 days of engineering, plus 2 to 5 h of corrected audio collected over a few weeks | Published single-speaker LoRA studies report roughly 15 to 25 % relative WER reduction. Those studies are on atypical or quantized-model speech, so expect less for a clear, typical voice | **Top pick for "train it on my voice".** Same model architecture, so no latency cost and almost no code change at run time |
| 5 | Noise suppression (DeepFilterNet/RNNoise) | ½ day to try | Often **negative** for Whisper on already clean audio | Only if your test set shows noise errors |
| 6 | Switch engine for real (Parakeet in production, or Qwen3-ASR) | 2 to 5 days for Parakeet via ONNX; 1 to 2 weeks for a NeMo/WSL2 setup | Uncertain for your voice; better built-in biasing on some | English-only removes the language blocker; Windows packaging (NeMo is Linux-first) is what's left |

Your voice is clean, studio-mic speech, so most of Whisper's remaining errors will be **words it has never seen**: game titles, emote names, chatter usernames, your own slang. That's why vocabulary biasing (2) comes before acoustic adaptation (3). Fine-tuning helps with your accent, pace and mumbles. It also teaches recurring names, but only names that are in the training audio.

---

## 1. Measure first (do this before anything else)

You can't tell whether a change helps without a fixed test set. Stream Hub already writes per-session text files from the hub, but it throws the phrase audio away.

- Add an opt-in **"Save phrase audio for training"** setting. The worker already has each phrase as a 16 kHz float32 array (`Phrase.audio` in `segmenter.py`). Write it as a 16-bit WAV with the stdlib `wave` module (no new dependency), plus one JSONL manifest line per phrase: file, start time, model text, `avg_logprob`, `no_speech_prob`. That works out to about 115 MB per hour of speech as 16 kHz/16-bit WAV, less if you use FLAC.
- Correct about **30 to 60 minutes** as a held-out test set. Start with the low-confidence phrases (low `avg_logprob` or low word `p`), because that's where the errors are. Don't use these phrases for training.
- Score with [`jiwer`](https://github.com/jitsi/jiwer). Normalize case and punctuation first, e.g. with Whisper's `EnglishTextNormalizer` from the [`openai/whisper`](https://github.com/openai/whisper) package. Keep a small script, e.g. `tools/eval_wer.py`, that runs any model/settings over the test set offline. The GPU is idle when you're not live, so this is free.

## 2. Cheaper wins without training

### 2a. Custom vocabulary via `hotwords` (biggest cheap win)

faster-whisper's `transcribe()` has a `hotwords` argument. In 1.2.1 `get_prompt()` (`faster_whisper/transcribe.py`, line 1532 in your venv), the hotwords go into the `<|startofprev|>` prompt **ahead of** the previous-text tokens on every call. Together they're capped at about 223 tokens. This is the same soft bias as `initial_prompt`, but it applies even when there's no previous text. Sources: [faster-whisper](https://github.com/SYSTRAN/faster-whisper), [overview of its advanced options](https://deepwiki.com/SYSTRAN/faster-whisper/8.2-advanced-features).

Today `engine.py` passes only the last 200 characters of the previous phrase as `initial_prompt`, and nothing at all when "Use the previous phrase as context" is off.

- Add a `vocabulary` setting (comma-separated, spelled exactly as you want it written). Pass it as `hotwords=` regardless of the context toggle.
- Auto-fill it from what the hub already knows: the current Twitch/YouTube category or game title, the BetterTTV/7TV/Twitch emote names in use, and the usernames of recent chatters. Keep it **short and current**: a few dozen terms, not hundreds. Prompt tokens are limited, and very long or irrelevant prompts can push Whisper into copying them out or hallucinating.
- Caveat: this is a soft bias. It fixes the spelling of a name it *almost* heard, but it can't make Whisper hear a word that's acoustically far off ([HF forum discussion](https://discuss.huggingface.co/t/adding-custom-vocabularies-on-whisper/29311)).

### 2b. Language: keep `en`

Keep `language="en"`. Forcing English skips per-phrase language detection (no misdetected one-word phrases) and lets the carried-over prompt stay English. Occasional non-English words will come out as a best-effort English guess, which is fine for an English-only transcript. Since nothing else needs the multilingual model, English-only models and engines (below) become options too.

### 2c. Audio path

- `audio.py` first asks WASAPI for 16 kHz (`auto_convert=True`). Failing that, it captures at the native rate and uses a **linear-interpolation resampler with a box filter**. A box filter is a weak anti-aliasing filter. Log which path is active. If it's the fallback, swap in a proper polyphase resampler such as [`soxr`](https://github.com/dofuuz/python-soxr) or `scipy.signal.resample_poly`, or capture at 48 kHz and resample once with one of those.
- `channels=1` takes the interface's **input 1**. Make sure the mic is on input 1 (or add a channel picker), and that the SSL's monitor-mix/loopback isn't feeding game audio into what's captured.
- **Gain**: aim for speech peaks around −12 to −6 dBFS with no clipping. A consistently quiet signal hurts both Silero VAD and Whisper. A cheap diagnostic is logging per-phrase RMS and peak. Fixed digital gain is fine; avoid aggressive compression or limiting.
- **Noise suppression is not a free win.** Recent evaluations found that speech-enhancement front-ends often *raise* Whisper's WER, more so for larger models, because they add artifacts the model never saw ([arXiv 2603.04710](https://arxiv.org/abs/2603.04710), [arXiv 2512.17562](https://arxiv.org/abs/2512.17562)). With a dynamic or condenser mic on a good interface, skip it. Try [DeepFilterNet](https://github.com/Rikorose/DeepFilterNet) only if your test set shows errors during fan, keyboard or game-bleed noise, and keep it if WER actually drops. An OBS-side noise filter doesn't affect Stream Hub, which captures the raw mic.

### 2d. Model and decoding settings (already supported or one line)

- Try **`large-v3`** on the test set. It has 32 decoder layers to turbo's 4. It's usually a bit more accurate, notably on non-English speech, at roughly 2× the decode time. On a 4080 SUPER that's still well under real time for ≤30 s phrases (estimate; measure it). It uses about 4 GB of VRAM versus about 2 GB.
- `distil-large-v3` (English-only, already a setting option) is worth one run on the test set too. It's usually a little less accurate than `large-v3` on clean speech, so expect turbo or `large-v3` to win, but it's free to check.
- Worth trying in `transcribe()`: `hallucination_silence_threshold` together with word timestamps (already on), `no_repeat_ngram_size=3` if you see loops, and keeping `beam_size=5`.
- VAD: the current defaults (0.5 threshold, 500 ms silence, 200 ms padding) are reasonable. If phrase starts get clipped ("…ey chat"), increase the segmenter's `pad_ms` to 300 to 400 ms or lower the threshold to 0.35 to 0.4. Phrases cut mid-sentence lose context and hurt accuracy. Raising `min_silence_ms` to 700 to 800 ms helps if you pause mid-thought.

## 3. Fine-tuning Whisper on your own voice (top pick for adaptation)

### Full fine-tune vs LoRA

- **Full fine-tune** of `large-v3-turbo` (≈809 M params) with AdamW needs about 16 bytes/param for weights, gradients and optimizer state. That's about 13 GB before activations, so it doesn't fit 16 GB without 8-bit optimizers or CPU offload. `large-v3` (1.55 B) definitely doesn't fit. A full fine-tune also overfits easily on a few hours of one speaker.
- **LoRA (PEFT)** trains about 1 % extra parameters, fits easily, trains several times faster, and has **no inference cost once merged**. Single-speaker personalization work uses it for exactly these reasons ([DIY customized ASR, arXiv 2611.11327](https://arxiv.org/abs/2611.11327); [AWS LoRA guide](https://aws.amazon.com/blogs/machine-learning/fine-tune-whisper-models-on-amazon-sagemaker-with-lora)). A 2026 single-speaker study on large-v3 found **LoRA on the encoder attention** to be the largest lever, and decoder-only adaptation to be weak ([arXiv 2609.02735](https://arxiv.org/abs/2609.02735)). So target `q_proj, k_proj, v_proj, out_proj` in both encoder and decoder.
- Reported gains: about 15 % relative WER reduction on quantized Whisper with about 1 % speaker-specific parameters ([arXiv 2309.09136](https://arxiv.org/abs/2309.09136)), and about 22 to 23 % for LoRA/AdaLoRA on dysarthric speech ([arXiv 2505.12991](https://arxiv.org/abs/2505.12991)). Typical-speech gains are smaller because the baseline is already good ([personalization-gains analysis, arXiv 2610.17019](https://arxiv.org/abs/2610.17019)). Expect real but modest improvements. The biggest effect is usually on your recurring names and phrasing, which is also where `hotwords` helps.

### How much data

No source gives a clean minutes-to-WER curve for a typical single speaker. The studies above work with tens of minutes to a few hours per speaker. A practical plan:

- **Minimum useful**: about 1 h of *corrected* speech. **Good**: 2 to 5 h. Beyond that, returns diminish for one speaker.
- What matters most is **corrected labels**, not volume. Training on Whisper's own uncorrected output (self-training) mostly teaches it its own mistakes. Correct a phrase whenever the model was unsure; high-confidence phrases can be spot-checked.
- Keep labels in the style you want out: casing, punctuation, how emotes and usernames are spelled.
- Drop non-English phrases from the training set. Mixing in a little generic English speech (e.g. a few hundred Common Voice clips) limits forgetting. Since only English matters, it's fine if the adapter degrades other languages.

### How to collect it with Stream Hub

1. Use the opt-in phrase-audio saving from §1 (WAV plus a JSONL manifest of model text and confidences).
2. Correct the phrases. The cheapest route is editing a CSV. A nicer one is a small "review phrases" page in the dashboard that plays the audio and lets you fix text, sorted by lowest confidence.
3. Split by **session**, not by phrase, so train and test don't share a stream.

### Tooling and recipe

- Base recipe: Hugging Face [Fine-Tune Whisper with 🤗 Transformers](https://huggingface.co/blog/fine-tune-whisper) (`WhisperForConditionalGeneration`, `Seq2SeqTrainer`), plus [PEFT's Whisper LoRA guide](https://huggingface.co/docs/peft/main/task_guides/int8-asr). You don't need its int8 part on a 16 GB card for turbo; plain bf16 or fp16 LoRA is simpler.
- Suggested starting hyperparameters: LoRA r=32, alpha=64, dropout 0.05, encoder+decoder attention. LR 1e-4 (LoRA), warmup 50 steps, 3 to 5 epochs, effective batch 16 (gradient accumulation), bf16, gradient checkpointing. Early stopping on held-out WER.
- Run it as a **separate offline script** (e.g. `tools/finetune_whisper.py`) in its own venv. Torch, transformers, peft, datasets, accelerate and jiwer are big, and the app shouldn't depend on them. PyTorch CUDA wheels work natively on Windows, so WSL isn't required.

### Converting for faster-whisper

```powershell
# after training: merge the adapter into the base weights
#   model = PeftModel.from_pretrained(base, adapter_dir).merge_and_unload(); model.save_pretrained("merged")
#   processor.save_pretrained("merged")
ct2-transformers-converter --model merged --output_dir whisper-turbo-me-ct2 --copy_files tokenizer.json preprocessor_config.json --quantization float16
```

`ct2-transformers-converter` ships with `ctranslate2`, which is already installed (4.9.2). faster-whisper's README says the converter works for fine-tuned models. If `tokenizer.json` is missing, copy it from the base model, since Whisper tokenizers are identical within a generation ([example](https://huggingface.co/kavithajohn/whisper-telugu-medium-ct2); [conversion gist](https://gist.github.com/AmgadHasan/389ca9772e4d505a0d1e9be693064b2e)). `WhisperModel("path/to/whisper-turbo-me-ct2", device="cuda", compute_type="float16")` then loads it like any built-in model. You must **merge** LoRA before converting, because CTranslate2 doesn't load PEFT adapters.

### Hardware/time on an RTX 4080 SUPER (estimates, verify on first run)

| Step | Estimate |
|---|---|
| LoRA training, turbo, 3 h audio × 4 epochs, bf16 | about 30 to 90 min, about 8 to 12 GB VRAM at batch 8 with checkpointing |
| LoRA training, large-v3, same | about 2 to 3× longer, about 12 to 15 GB (tight; lower the batch size) |
| Conversion to CT2 | minutes |
| Live latency after | **unchanged**: same architecture and same CT2 float16 kernels |

For scale, AWS reports 3 epochs of LoRA on 12 h of audio with large-v2 on an 8 GB GPU in 6 to 8 h ([AWS](https://aws.amazon.com/blogs/machine-learning/fine-tune-whisper-models-on-amazon-sagemaker-with-lora)). A 4080 SUPER with turbo's 4-layer decoder and a few hours of data should be far faster. Train while you're offline; `only_while_live` already frees the GPU then.

### Risks

- Overfitting or forgetting: early-stop on held-out WER, keep some generic English data in the mix, and keep the stock model one setting away.
- Hallucination changes: re-check `no_speech_prob`/`avg_logprob` filtering thresholds on the fine-tuned model, since its confidence calibration shifts.
- Retrain when your vocabulary drifts (new game). Or keep the model general and let `hotwords` carry the current names.

## 4. Alternative engines (local, Windows, NVIDIA)

| Engine | Strengths | Against, for this use |
|---|---|---|
| **NVIDIA Parakeet TDT 0.6B v2/v3** (NeMo) | Very fast, strong English WER ([Open ASR Leaderboard paper](https://arxiv.org/abs/2510.06961)); **word boosting** for TDT since NeMo 2.5 ([NeMo word boosting](https://docs.nvidia.com/nemo/speech/latest/asr/asr_customization/word_boosting.html)); fine-tunable in NeMo | v2 (English) is the one to use ([Canary-1B-v2/Parakeet-v3 paper](https://arxiv.org/abs/2509.14128)). NeMo targets Linux, so on Windows it's WSL2 or ONNX via [sherpa-onnx](https://github.com/k2-fsa/sherpa-onnx). TDT boosting has one global boost score and no OOV boosting ([NIM customization docs](https://docs.nvidia.com/nim/speech/latest/asr/customization/customization.html)) |
| **NVIDIA Canary-1B-v2 / Canary-Qwen-2.5B** | Top-tier English accuracy; GPU phrase boosting supports Canary | Canary-Qwen-2.5B is English-only, which now fits; heavier (2.5 B, needs a real GPU share alongside OBS); same NeMo-on-Windows problem |
| **Qwen3-ASR (0.6B/1.7B, open weights 2026)** | Leads recent open English rankings; **context biasing through a text prompt**, trained for it ([Qwen3-ASR technical report](https://arxiv.org/abs/2601.21337)) | Newer stack; streaming/fast path is via vLLM, which is Linux-only (WSL2). Plain transformers inference on Windows is slower. Fine-tuning tooling is less mature than Whisper's |
| **faster-whisper (current)** | Native Windows, already integrated, CT2 is fast, mature fine-tuning and conversion path | Biasing is only a soft prompt; turbo can't translate |

Leaderboard numbers shift between versions and normalizations ([MarkTechPost overview, Jul 2026](https://www.marktechpost.com/2026/07/23/best-open-speech-recognition-asr-models-in-2026-wer-languages-latency-and-license-compared/)). Differences of a point or so on public sets say little about *your* voice and vocabulary. The test set from §1 is what decides. **Verdict:** keep faster-whisper as the default, and run the Parakeet bake-off in §4a as soon as the test set exists. Qwen3-ASR is the fallback if names stay wrong under both.

### 4a. Parakeet in depth

#### Which Parakeet

| Model | What it is | For Stream Hub |
|---|---|---|
| [**parakeet-tdt-0.6b-v2**](https://huggingface.co/nvidia/parakeet-tdt-0.6b-v2) (May 2025) | 600 M FastConformer-TDT, English, offline (whole phrase at once). Punctuation and capitals, word timestamps, up to 24 min per pass. Open ASR avg WER **6.05** (LibriSpeech clean 1.69, AMI 11.16); RTFx about 3,380. CC-BY-4.0 (attribution required). Fine-tunable in NeMo | **The one to test.** It's a drop-in for Stream Hub's phrase-at-a-time design, mature, and has ONNX ports |
| [**parakeet-unified-en-0.6b**](https://huggingface.co/nvidia/parakeet-unified-en-0.6b) (Apr 2026) | 600 M RNN-T, English, one set of weights for offline *and* buffered streaming (160 ms to 2 s latency). Offline avg WER 5.91; streaming 6.29 at 1.12 s, 6.52 at 0.56 s, 8.44 at 0.16 s. NVIDIA Open Model License, NeMo 2.7.3+ | Interesting later for **live partial captions while you talk**. But the card says it's inference-only for now (training pipeline "soon"), and it needs NeMo |
| [nemotron-speech-streaming-en-0.6b](https://huggingface.co/nvidia/nemotron-speech-streaming-en-0.6b) | Cache-aware streaming RNN-T, English | Lower streaming latency than unified; same NeMo dependency |
| [parakeet_realtime_eou_120m-v1](https://huggingface.co/nvidia/parakeet_realtime_eou_120m-v1) | 120 M streaming with end-of-utterance token, **no punctuation or capitals**, avg WER 9.30 | Built for voice agents; less accurate. Skip |
| parakeet-tdt-0.6b-v3, [nemotron-labs-unified-asr-0.6b](https://huggingface.co/nvidia/nemotron-labs-unified-asr-0.6b) | Multilingual (25 European languages) siblings | No benefit for English-only |

For comparison, Whisper large-v3 averages **7.44** on the same leaderboard ([Open ASR Leaderboard paper](https://arxiv.org/abs/2510.06961)), and turbo is usually a little behind large-v3. On clean read speech (LibriSpeech clean) both are already under 2 % WER. The gap is mostly on harder audio: conversation, accents, noise.

#### Why it might beat Whisper for a streamer

- **Fewer hallucinations.** Whisper is an autoregressive text decoder and is known to invent text in silence and non-speech, e.g. "Thanks for watching!" ([Careless Whisper, arXiv 2402.08021](https://arxiv.org/abs/2402.08021)). Stream Hub's `no_speech_prob`/`avg_logprob` filters exist for this. A transducer like Parakeet emits tokens aligned to audio frames, so it tends to output nothing for music or noise rather than inventing sentences. That's a real plus with game audio, laughter and keyboard noise around speech. Verify it on your own audio, though; I found no controlled study for this exact case.
- **Noise robustness is documented.** v2's card reports avg WER 6.05 clean, 6.95 at 10 dB SNR, 8.23 at 5 dB SNR (MUSAN noise).
- **Speed.** It's far faster than Whisper, but at one live stream both are already fast enough, so this matters little. VRAM is about 2 GB, comparable to turbo.

#### Why it might not

- **No prompt or context.** There's no `initial_prompt`, so the previous phrase can't help the next one. Vocabulary help comes only from word boosting (below).
- **Different confidence signals.** It has no `avg_logprob` or `no_speech_prob`. NeMo has its own confidence estimation, on a different scale. Stream Hub's hide-filters treat `None` as "show". `connector.is_hidden` already handles that, but they'd need a Parakeet-specific replacement or would simply be off.
- **Windows is not supported by NeMo.** NeMo's install page never mentions Windows; its CUDA extras are Linux ([NeMo install](https://docs.nvidia.com/nemo/speech/latest/starthere/install.html)). So it's **ONNX on Windows**, or **NeMo in WSL2/Docker**.
- **Licence.** v2 is CC-BY-4.0, so credit NVIDIA if you redistribute anything. Fine for a local app.

#### Word boosting (Parakeet's answer to `hotwords`)

- NeMo's **GPU-PB phrase boosting** works with TDT/RNN-T, greedy or beam decoding. It's shallow fusion at decode time, so no retraining ([NeMo word boosting](https://docs.nvidia.com/nemo/speech/latest/asr/asr_customization/word_boosting.html)). Pass a phrase list (`boosting_tree.key_phrases_list`, or a file) and tune `boosting_tree_alpha` on your data. The docs say phrases for parakeet-tdt-0.6b-v2 must be **written with the capitals you want**, since the model outputs cased text. Per-stream lists are supported for greedy RNN-T/TDT.
- NVIDIA's deployment docs say TDT boosting uses one boost score for all words, with no out-of-vocabulary or negative boosting, and recommend up to about 500 words ([NIM customization](https://docs.nvidia.com/nim/speech/latest/asr/customization/customization.html)). A few dozen current game, emote and chatter names fit comfortably.
- **The catch:** GPU-PB lives in NeMo. On native Windows via ONNX, boosting depends on the runtime. [sherpa-onnx](https://k2-fsa.github.io/sherpa/onnx/hotwords/index.html) supports hotwords for transducer models, with phrases converted to model tokens, and ships a converted `parakeet-tdt-0.6b-v2` model. I couldn't confirm that its hotwords work with that model, or that there's a prebuilt Windows CUDA wheel. Its docs show building from source for Windows with an NVIDIA GPU. I found no boosting option in [onnx-asr](https://pypi.org/project/onnx-asr/).

#### Running it in Stream Hub on Windows: three paths

1. **onnx-asr + onnxruntime-gpu (native Windows; easiest).** [onnx-asr](https://pypi.org/project/onnx-asr/) supports Parakeet v2 and v3 on Windows with CUDA/TensorRT/DirectML, takes 20 to 30 s clips (Stream Hub's phrases are at most 30 s), and loads models from Hugging Face. Its PyPI page warns that onnxruntime 1.24.1 is incompatible, so pin another version. It has **no boosting** and no fine-tuning, but it's perfect for the bake-off and fine as a production engine if Parakeet wins without boosting.
2. **sherpa-onnx (native Windows, possible boosting).** More capable (hotwords, streaming models), but the Windows CUDA build and Parakeet hotwords both need verifying first. Budget a day to find out.
3. **NeMo in WSL2 (full features).** Gives you GPU-PB boosting, fine-tuning, and the unified streaming model. It means a Linux venv inside WSL2, with GPU passthrough via the Windows NVIDIA driver. The worker would run there. Stream Hub's worker currently opens the mic itself with sounddevice, which won't see Windows audio devices from WSL, so capture would have to stay in a Windows process that sends audio to the WSL worker over the existing pipe. That's a real restructure of `worker.py`/`bridge.py`. **Hybrid:** fine-tune in WSL2/NeMo, export to ONNX, and run it natively through path 1 or 2. NeMo can export ASR models to ONNX; sherpa-onnx documents converting NeMo transducers.

#### Fine-tuning Parakeet on your voice

- NeMo's recipe: `examples/asr/speech_to_text_finetune.py` with `init_from_pretrained_model="nvidia/parakeet-tdt-0.6b-v2"`. It reads JSONL manifests (`{"audio_filepath", "text", "duration"}` per line), which is exactly what §1's phrase-audio saving would produce. The docs suggest LR 1e-5 to 1e-4, a constant or cosine schedule rather than Noam warmup, and SpecAugment on ([NeMo fine-tuning](https://docs.nvidia.com/nemo/speech/latest/asr/fine_tuning.html)).
- At 600 M params, a **full** fine-tune is borderline-feasible in 16 GB with bf16 and small batches (about 10 GB of weights, gradients and Adam state before activations). NeMo also has an adapter framework ([NeMo adapters](https://docs.nvidia.com/nemo/speech/latest/core/adapters/intro.html)), the LoRA-like option, which is safer against forgetting with a few hours of one voice. NeMo's docs give no data-size guidance; the same 1 to 5 h of corrected audio estimate as for Whisper applies.
- Training needs NeMo, so WSL2 or Docker. Then export to ONNX for native Windows inference.

#### Bottom line on Parakeet

It's the strongest *English-only* alternative to faster-whisper, and it's cheap to evaluate. Run v2 through onnx-asr on the §1 test set, next to turbo and large-v3 with hotwords, comparing WER and also hallucinated lines in non-speech. If it wins clearly, add it as a second engine via onnx-asr. Consider the NeMo/WSL2 route only if you then want boosting, fine-tuning or live partial captions. If it doesn't win, the Whisper LoRA path stays the plan, and it's simpler to run natively on Windows.

## 5. What changes in `src/stream_hub/transcription/` for the top pick

This covers the no-training fixes, audio collection, and loading a fine-tuned model. Nothing here was implemented. The training and conversion scripts live outside the app.

**`settings/models.py` (`TranscriptionSettings`)**
- `vocabulary: str` for the hotwords, applied on reconnect, or live if passed through the worker config later.
- `custom_model_path: str`: a folder with a CT2 model. Add `"custom"` to the `model` Literal, or treat a non-empty path as an override. Validate that the folder contains `model.bin` and `tokenizer.json`.
- `save_training_audio: bool` (default off) and the folder to save into.

**`protocol.py` (`WorkerConfig`)**: carry the new fields to the worker.

**`engine.py`**
- `WhisperEngine.__init__`: accept `hotwords`. `WhisperModel(...)` already accepts a local directory, so a custom path needs no other change.
- `transcribe()`: pass `hotwords=self.hotwords`.
- `load_engine()`: use `cfg.custom_model_path` when set. The CPU fallback stays on `small`/`small.en`, since a fine-tuned large model on the CPU is too slow.

**`pipeline.py`**
- If `save_training_audio` is on, write `phrase.audio` as a WAV and append a manifest line (timestamp, model text, confidences). Do this in the worker, which has the audio, on a small background thread so disk writes never delay transcription.

**`audio.py`**: log whether WASAPI 16 kHz conversion or the in-app resampler is in use. Replace the linear/box `Resampler` with a polyphase one (`soxr` or `scipy`) if the fallback is common. Optionally add a channel picker for the 2-input interface.

**`segmenter.py`/`worker.py`**: expose `pad_ms` if the test set shows clipped phrase starts; otherwise no change.

**If Parakeet wins the bake-off**: add a `ParakeetEngine` in `engine.py` implementing the same `Engine` protocol via onnx-asr. Map its word timestamps to `EngineWord`, leave `avg_logprob`/`no_speech_prob` as `None` (the hub already treats `None` as "show"), and ignore `prompt`. Add `"parakeet-tdt-0.6b-v2"` to the `model` Literal with an engine switch in `load_engine()`. Add `onnx-asr`/`onnxruntime-gpu` to the transcription extras; `gpu.add_cuda_dll_dirs` already handles CUDA DLL paths and may need onnxruntime's added. Keep Silero VAD and the segmenter unchanged.

**New, outside the app**: `tools/eval_wer.py` (offline WER on the test set for any model/settings) and `tools/finetune_whisper.py` (LoRA train → merge → `ct2-transformers-converter`), with their own requirements file.

## Sources

- faster-whisper: https://github.com/SYSTRAN/faster-whisper (hotwords/prompt behavior checked in the installed 1.2.1 `transcribe.py`)
- faster-whisper advanced options: https://deepwiki.com/SYSTRAN/faster-whisper/8.2-advanced-features
- Whisper custom vocabulary discussion: https://discuss.huggingface.co/t/adding-custom-vocabularies-on-whisper/29311
- Whisper turbo announcement (no translation training): https://github.com/openai/whisper/discussions/2363
- HF fine-tune Whisper blog: https://huggingface.co/blog/fine-tune-whisper
- PEFT Whisper LoRA guide: https://huggingface.co/docs/peft/main/task_guides/int8-asr
- AWS: Fine-tune Whisper with LoRA: https://aws.amazon.com/blogs/machine-learning/fine-tune-whisper-models-on-amazon-sagemaker-with-lora
- CT2 conversion examples: https://gist.github.com/AmgadHasan/389ca9772e4d505a0d1e9be693064b2e, https://huggingface.co/rlabz/whisper-large-v3-ct2-float16, https://huggingface.co/kavithajohn/whisper-telugu-medium-ct2
- Single-speaker/personalization LoRA: https://arxiv.org/abs/2611.11327, https://arxiv.org/abs/2609.02735, https://arxiv.org/abs/2610.17019, https://arxiv.org/abs/2610.24572, https://arxiv.org/abs/2309.09136, https://arxiv.org/abs/2505.12991
- Denoising vs ASR accuracy: https://arxiv.org/abs/2603.04710, https://arxiv.org/abs/2512.17562; DeepFilterNet: https://github.com/Rikorose/DeepFilterNet
- NeMo word boosting: https://docs.nvidia.com/nemo/speech/latest/asr/asr_customization/word_boosting.html; NIM ASR customization limits: https://docs.nvidia.com/nim/speech/latest/asr/customization/customization.html
- Canary-1B-v2 & Parakeet-TDT-0.6B-v3: https://arxiv.org/abs/2509.14128
- Parakeet model cards: https://huggingface.co/nvidia/parakeet-tdt-0.6b-v2, https://huggingface.co/nvidia/parakeet-unified-en-0.6b, https://huggingface.co/nvidia/nemotron-speech-streaming-en-0.6b, https://huggingface.co/nvidia/parakeet_realtime_eou_120m-v1, https://huggingface.co/nvidia/nemotron-labs-unified-asr-0.6b
- NeMo install: https://docs.nvidia.com/nemo/speech/latest/starthere/install.html; fine-tuning: https://docs.nvidia.com/nemo/speech/latest/asr/fine_tuning.html; adapters: https://docs.nvidia.com/nemo/speech/latest/core/adapters/intro.html
- onnx-asr: https://pypi.org/project/onnx-asr/; sherpa-onnx hotwords: https://k2-fsa.github.io/sherpa/onnx/hotwords/index.html
- Whisper hallucinations (Careless Whisper): https://arxiv.org/abs/2402.08021
- Qwen3-ASR technical report: https://arxiv.org/abs/2601.21337
- Open ASR Leaderboard paper: https://arxiv.org/abs/2510.06961; 2026 overview: https://www.marktechpost.com/2026/07/23/best-open-speech-recognition-asr-models-in-2026-wer-languages-latency-and-license-compared/
- sherpa-onnx: https://github.com/k2-fsa/sherpa-onnx; soxr: https://github.com/dofuuz/python-soxr; jiwer: https://github.com/jitsi/jiwer
