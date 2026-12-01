# 代码代理的短程轨迹纠偏

当学生的工具调用出错时，把同一工作树交给教师续做几步。保留能由工具反馈或测试证实的改进，再用原始 token 序列训练学生。本文记录了我们在 Gemma 4 Developer Agent 比赛中的一次实作。

[Kaggle 在线阅读](https://www.kaggle.com/code/fjnulinweisong/gemma-agent-trajectory-correction) · [技术报告（Markdown）](REPORT.zh-CN.md) · [技术报告（PDF）](REPORT.zh-CN.pdf) · [实验记录摘录](evidence.json)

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

1. **在学生轨迹标出切点。** 记录题目和源码版本、此前可见的消息与工具回执、工作树、剩余时间和调用额度。写下一条可检查的预期，例如“本次替换必须在原目标行产生差异”。同题两个温度的轨迹可帮助审阅者定位分歧。
2. **恢复当时的状态。** 实现 [`Session`](collection.py) 的四个方法。用 `checkpoint_id()` 绑定恢复后的工作树、可见前缀和预算，`execute()` 交给实际工具执行器。向 `short_branch` 提供教师生成函数，返回原始回复 ID、从工具调用解析出来的 token 位置以及实际调用。参考补丁、另一分支和事后测试由审阅端持有。
3. **判读一次动作。** 将原学生与教师的工具回执、diff 和验证放在一起。把判定理由及回复内从零开始的 offset 写入 `Review`。`LOCAL_BEHAVIOR` 记录能核对的局部进展，`TASK_REPAIR` 还需要同一校准裁判的失败到通过，`NORMAL_REFERENCE` 保留原学生的正确动作。两边做法等效、证据不足或行为退化的候选留在审阅记录。决定由审阅者作出，样例代码只处理已经判定的动作。
4. **给选中的位置打分。** 让 `teacher_next(prefix_ids)` 和 `qat_next(prefix_ids)` 各返回一个同词表的一维 logits 张量。使用模型本身的最终 softcap，用评分温度 1，保留全词表，再由 `freeze_action` 取教师 top-k 和其余词元的合计概率。自由生成的采样温度单独记录。若历史归档只有文本，单列模板重建来源并核对边界。本次实验包含 57 个这类目标动作。
5. **训练与评测。** 对同一冻结数据调用 [`balance_rows`](training.py) 取得每行权重。`causal_row_loss` 接受单个完整序列的输出，内部取目标位置前一位的 logits。接入分块输出头时，也可自行选取这些位置，将已应用模型 softcap 的 logits 传给 `selected_loss`。按行均匀遍历，把每行均值乘对应权重，只更新适配器。在同一提示、温度及预算下从头跑底座和适配器，每题记双方得失。另留一整个仓库检验迁移。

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

本目录给出采集接口、样本构造、配权与损失的可移植实现。模型服务、评测沙箱和多卡调度由使用者接入。CPU 样例可独立运行；复现表中的 31B 成绩还需要原始运行数据和竞赛执行环境。

## 同赛资料

Idris 在复现本中把论文的表和计算它们的数据逐项对应。omallo 公开了逐题配对记录及事前约定的选型规则。Akinboro 和 Enoch 给出了从错误中恢复的训练对照与未能胜过底座的结果。三份材料都可以与这里的整题评测对读。[Idris 的复现本](https://www.kaggle.com/code/muhammedidris28/git-history-as-a-gym-reproduce-every-number) · [omallo 的复现本](https://www.kaggle.com/code/omallo/reproduce-gemma-4-lora-distillation-paper) · [Akinboro 与 Enoch 的研究](https://www.kaggle.com/competitions/gemma-4-developer-agent-paper/writeups/new-writeup-1794526781952)

本目录原创代码与文稿采用 [MIT 许可](LICENSE)。技术报告注明了社区评测配置的作者。模型与竞赛材料可从原发布方获取。[Gemma BF16](https://huggingface.co/google/gemma-4-31B-it) · [Gemma QAT](https://huggingface.co/google/gemma-4-31B-it-qat-w4a16-ct) · [比赛数据](https://www.kaggle.com/competitions/gemma-4-developer-agent/data)
