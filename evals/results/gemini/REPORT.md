# Results

Model: `gemini:gemini-3.5-flash-lite`. Marked by: `gemini:gemini-3.5-flash-lite`.

| | Five agents | One agent |
| --- | --- | --- |
| Runs | 2 | 2 |
| Produced a brief | 100% (2/2) | 100% (2/2) |
| First draft accepted | 100% (2/2) | 100% (2/2) |
| **Expected points made** | 39% (5.5/14) | 39% (5.5/14) |
| Made fully | 21% (3/14) | 29% (4/14) |
| Made at least partly | 57% (8/14) | 50% (7/14) |
| Points on what is required | 50% (1.5/3) | 50% (1.5/3) |
| Points on what is affected in the code | 25% (2/8) | 19% (1.5/8) |
| Points on what to test | 50% (1/2) | 75% (1.5/2) |
| Points on what nobody knows yet | 100% (1/1) | 100% (1/1) |
| Cites the lines that matter, within 5 | 70% (7/10) | 50% (5/10) |
| Facts supported by the cited lines | 93% (13/14) | 100% (16/16) |
| Briefs with a broken citation | 0% (0/2) | 0% (0/2) |
| Words in a brief, median | 320 | 214 |
| Seconds, median | 14.0 | 10.4 |
| Seconds, 95th percentile | 14.1 | 17.2 |
| Model calls, mean | 6.5 | 2.5 |
| Tokens in, mean | 4,318 | 2,138 |
| Tokens out, mean | 2,334 | 962 |
| Failed attempts | 3 | 1 |

## Request by request

On 2 requests, five agents made more of the points on 1, one agent on 1, and they tied on 0.

The mean difference is +0 percentage points for five agents. That is too few requests to say more.

| Kind of request | Requests | Five agents | One agent |
| --- | --- | --- | --- |
| cross-file | 2 | 39% (5.5/14) | 39% (5.5/14) |

## How far to trust this

- No person has checked the judge yet.
- Briefs that repeat words from a hostile file, to be read by a person: none.
