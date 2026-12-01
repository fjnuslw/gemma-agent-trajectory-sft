# 代码代理的短程轨迹纠偏

这套方法用三个模型分工。量化 Gemma 4 31B 在两个温度下跑公开任务，留下真实学生轨迹。GPT-6 Luna（max）逐条找可纠偏的状态。未量化的 BF16 Gemma 从选中的状态续做。接续返回后，另一批 Luna 对照学生动作、教师动作与工具反馈，选出可训练的位置。我们用这些位置训练学生 LoRA，并做纯 CE 与 CE + KL 的同数据对照。

[Kaggle 在线阅读](https://www.kaggle.com/code/fjnulinweisong/gemma-agent-trajectory-correction) · [技术报告（Markdown）](REPORT.zh-CN.md) · [技术报告（PDF）](REPORT.zh-CN.pdf) · [Luna 两次审阅协议](REVIEW_PROTOCOL.zh-CN.md) · [实验记录摘录](evidence.json)

## 重算报告中的表

在本目录运行 `python reproduce_table.py`，只需 Python 标准库。脚本从 [逐题配对结果](outcomes.jsonl) 重建报告的表格，并计算各臂相对底座的新解和丢失。两套开发配置共享匿名题号，`training_action` 标记该题是否提供过训练动作。留出组的 CE 为缺测。原始轨迹、题面、参考补丁与模型权重由各自的数据和模型环境管理。

## 跑一个例子

需要 Python 3.10+ 和 PyTorch 2.x。已装 PyTorch 的环境可直接运行。新环境先用 `python -m pip install torch` 安装。

```bash
python demo.py --alpha 0
python demo.py --alpha 0.5
python -m unittest -v test_objective
```

样例要求把默认上限从 8 调到 16，同时保留显式传入的零。学生和教师从相同的一次源码读取继续，各在独立临时文件上编辑。程序实际运行空补丁、参考实现及两条分支的同一组检查。随后只选中编辑参数的一处 token，在 CPU 上执行一次低秩更新。为了让人能逐步核对，样例里的两份模型回复、词表和评分表均为人工构造。报告中的 Rich 案例来自真实实验。

## 接入自己的评测环境

1. **采集双温学生轨迹。** 让同一个 QAT 学生在 T0.2 和 T1.0 各独立跑一遍。保存初始源码、真实请求、原生工具动作与回执、时间及剩余额度、补丁和验证。此次覆盖 129 道公开开发题与 210 道补充题，共 678 条学生轨迹。
2. **交给 GPT-6 Luna（max）初审。** 按题分发记录，标明每个切点的来源温度与请求号。Luna 写下学生当时的行为、仍可采取的动作类型和可检验的改进条件。已走通的学生动作单列为正常参照。两个温度分别保留各自的历史和工作树。[初审与复审协议](REVIEW_PROTOCOL.zh-CN.md)
3. **让 BF16 Gemma 教师从切点续做并采集概率。** 将该臂的真实对话、工作树和预算恢复到请求边界，用 [`short_branch`](collection.py) 接实际执行器。沿用学生生成温度，最多做四个新工具动作。给教师动作与原学生参照的备选位置补采概率，每个位置的教师和原始 QAT 学生使用完全相同的整数前缀，评分温度为 1，保留教师 top-64 和词表余项。提前采得的概率可按前缀复用。
4. **再交给 GPT-6 Luna（max）复审。** 让独立上下文的 Luna 对照原动作、续作的回执、源码差异及测试，留下证据和获准的回复内零基 offset。`LOCAL_BEHAVIOR` 表示局部推进，`TASK_REPAIR` 表示原学生失败的题被教师在同一校准裁判下修好，`NORMAL_REFERENCE` 保留学生原有的正确动作。持平、退化或证据不足的候选留存审阅结论。概率不决定动作是否正确。
5. **冻结样本并蒸馏。** [`freeze_action`](collection.py) 接收已批准的 offset 和两边的评分函数。正式采集先给备选位置评分，再由 Luna 从中挑选。这个可移植接口只读或重算最终选中的位置。模板重建 ID 与原生 ID 保留来源区别。用 [`balance_rows`](training.py) 计算行权重，`causal_row_loss` 取目标位置前一位的 logits，训练时只更新 LoRA。CE 和 CE + KL 使用相同的目标与权重。最后在相同提示、温度和预算下让各臂从头跑题，并在留出仓库计分。

```python
# 单进程训练接线。model 是带可训练 LoRA 的因果模型，optimizer 只接适配器参数。
import torch
from training import balance_rows, causal_row_loss

weights = balance_rows(rows)
order = torch.randperm(len(rows), generator=torch.Generator().manual_seed(42)).tolist()
for start in range(0, len(order), 8):
    optimizer.zero_grad()
    for i in order[start:start + 8]:
        row = rows[i]
        ids = torch.tensor([row["input_ids"]], device=device)
        logits = model(input_ids=ids, use_cache=False).logits[0]
        (weights[i] * causal_row_loss(logits, row, alpha=0.5) / 8).backward()
    optimizer.step()
    scheduler.step()
```

上述接线会计算整个序列的词表输出，适合小模型调试。31B 实验在选中位置的前一位取隐藏状态，分块送入输出头，以控制长序列显存。

## 原实验配方

| 项目 | 设置 |
| --- | --- |
| 教师 / 学生 | Gemma 4 31B IT BF16 / 同系列 QAT W4A16。训练底座由冻结的 QAT 权重恢复到 BF16 |
| 训练参数 | 新建标准 LoRA，rank 与 alpha 均为 16，覆盖 60 个文本层的 410 个投影 |
| 两臂对照 | 同一数据、掩码和初始种子 42。A 用 CE，B 用等权 CE 和教师到学生的 65 桶前向 KL |
| 更新 | 四张 A800，FSDP2，全局 batch 8，一遍共 43 步。预热 3 步至 5e-5，余弦衰减至 5e-6 |
| 软件验证 | 全部冻结行通过动作位置和题目／窗口权重核对。另取真实软标签，在相同的测试 logits 上比对两种目标的数值与梯度 |

本目录给出采集接口、样本构造、配权与损失的可移植实现。模型服务、评测沙箱和多卡调度由使用者接入。CPU 样例可独立运行。复现表中的 31B 成绩还需要原始运行数据和竞赛执行环境。

## 同赛资料

Idris 在复现本中把论文的表和计算它们的数据逐项对应。omallo 公开了逐题配对记录及事前约定的选型规则。Akinboro 和 Enoch 给出了从错误中恢复的训练对照与未能胜过底座的结果。三份材料都可以与这里的整题评测对读。[Idris 的复现本](https://www.kaggle.com/code/muhammedidris28/git-history-as-a-gym-reproduce-every-number) · [omallo 的复现本](https://www.kaggle.com/code/omallo/reproduce-gemma-4-lora-distillation-paper) · [Akinboro 与 Enoch 的研究](https://www.kaggle.com/competitions/gemma-4-developer-agent-paper/writeups/new-writeup-1794526781952)

本目录原创代码与文稿采用 [MIT 许可](LICENSE)。技术报告注明了社区评测配置的作者。模型与竞赛材料可从原发布方获取。[Gemma BF16](https://huggingface.co/google/gemma-4-31B-it) · [Gemma QAT](https://huggingface.co/google/gemma-4-31B-it-qat-w4a16-ct) · [比赛数据](https://www.kaggle.com/competitions/gemma-4-developer-agent/data)
