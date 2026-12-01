# Sources and attribution

The report describes an experiment in the [Gemma 4 Developer Agent competition](https://www.kaggle.com/competitions/gemma-4-developer-agent). Model releases are [Gemma 4 31B IT](https://huggingface.co/google/gemma-4-31B-it) and the [W4A16 QAT model](https://huggingface.co/google/gemma-4-31B-it-qat-w4a16-ct). The portable training example uses PyTorch.

The Patchsmith comparison uses the agent by [Hanif Noer Rofiq](https://www.kaggle.com/code/hanifnoerrofiq/patchsmith-gemma-4-developer-agent) and [Den Pugovkin’s V5 configuration](https://www.kaggle.com/code/denpugovkin/gemma-4-repair-lab-compare-before-you-submit?scriptVersionId=368688087). Jinja holdout tasks come from [Muhammed Idris’s public task collection](https://www.kaggle.com/datasets/muhammedidris28/git-history-gym). The per-task file contains paired evaluation outcomes. The local CPU demonstration uses an original synthetic example.

The repository’s MIT license covers its original implementation and documentation. The cited projects and upstream models retain their respective licenses.
