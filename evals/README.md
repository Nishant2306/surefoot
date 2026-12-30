# Evaluation

Does a team of five agents write better briefs than one agent? And does losing a worker change the result?

There are 25 invented requests, each with a few small files and 5 to 8 points that a good brief should make. [CASES.md](CASES.md) lists them all. The points were written before any model saw a request, and the agents never see them.

## How it is measured

- **Same conditions.** Each request goes through both workflows with the same model, files, limits and reviewer. The two take turns to go first.
- **Points made.** A model reads each brief and decides whether it makes each point fully, partly or not at all. Partly counts as half. The model is not told which workflow wrote the brief. It must quote the brief, and code checks that the quotes are really there.
- **Facts supported.** The same model gets each fact with the lines it cites, and decides whether they show it.
- **Checks without a model.** Whether citations point at real lines, whether they lead to within five lines of what matters, and how long everything took.
- **A person checks the judge.** They mark a sample of the briefs without seeing the workflow or the judge's answers. The report says how often they agreed.
- **Failures count.** A run without a brief makes no points. A wrong key or an empty daily quota stops the evaluation instead, because it says nothing about the workflow.
- **Lost workers.** Ten more team runs lose a worker, two at each stage, after its work is stored but before it is recorded.

## What the trial changed

A trial on two requests, `admin-audit-log` and `archive-projects`, showed that the first way of marking did not work. The judge could only say yes or no and give one quote. It was too strict, and once gave two briefs different marks for saying the same thing. Three answers and several quotes fixed this: two separate passes then agreed on 27 of 28 answers.

The requests, the points and the agents did not change. The person's check leaves out these two requests, because the judge was corrected on them.

## Run it

With the scripted model this is free, needs no key and takes about half a minute:

```
python -m evals run
python -m evals grade
python -m evals report
```

Add `--model gemini` to each command for real results. Runs are saved one at a time in `results/`, so you can stop and run the same command again. `--max-calls` limits how many calls one command makes, and `python -m evals check --model gemini` starts the person's check.

## Limits

- The judge is the same model that wrote the briefs. That should help or hurt both workflows alike, but it is one reason a person checks a sample.
- 25 invented requests are not real projects, and the files are short. One agent can read all of them at once, which may not hold for a large codebase.
- Runs happen in one process on a laptop. Times leave out cloud queues and starting servers.
- Ten runs with a lost worker can show that work is recovered. They are too few to measure a small change in quality.
