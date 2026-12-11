# Local model weights (never downloaded at runtime)

    models/
      bge-m3/   BAAI/bge-m3 snapshot (config.json, model.safetensors or pytorch_model.bin, tokenizer files)
      llm/      the vLLM model directory, e.g. Qwen3-Next-80B-A3B-Instruct (or its FP8/AWQ variant)

`offline/build-bundle.sh` fills these on the connected PC; `offline/install.sh` copies them on-prem.
