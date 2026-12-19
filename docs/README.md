# FedQ — Federated Database Query Engine

**Project for ADSA (Advanced Data Structures & Algorithms) and ADBMS (Advanced Database Management Systems).**

FedQ lets a user write one SQL query over data stored in **PostgreSQL**, **MongoDB** and **CSV files**. It works out which source holds each table, sends as much work as possible to each source (filters, projections, local joins, aggregates), picks a cheap join order with a cost model, runs the pieces in parallel, combines the results, and shows exactly how it did it.

The result matters less than **how efficiently FedQ gets it**, and that it provably gets the **same** answer no matter which strategy is used.

## Planning documents

| # | Document | What it answers |
|---|----------|-----------------|
| 01 | [Requirements & scope](01-requirements.md) | What FedQ must do, the SQL it supports, what is out of scope |
| 02 | [System design](02-system-design.md) | Architecture, components, data flow, interfaces, catalogue, APIs |
| 03 | [Algorithms (ADSA)](03-algorithms.md) | Join-order DP and greedy, hash join, scheduler, Bloom filter, complexity |
| 04 | [Evaluation plan](04-evaluation-plan.md) | Strategies compared, metrics, TPC-H split, correctness oracle |
| 05 | [Frontend design](05-frontend-design.md) | Pages, features, how users explore sources and plans |
| 06 | [Implementation plan](06-implementation-plan.md) | Releases, milestones in build order, tasks, acceptance criteria |
| 07 | [Decisions & open questions](07-decisions.md) | Choices made, alternatives rejected, things still to decide |
| 08 | [Dev environment setup](08-dev-setup.md) | What to install on this Mac and how to run everything |

## One-paragraph pitch

Organisations keep data in many independent systems. Moving everything into one warehouse is slow, costly and duplicates data. A federated query engine leaves data where it is and answers queries across sources on demand. The hard part is efficiency: a naive engine pulls whole tables over the network and joins them locally. FedQ uses **predicate and projection pushdown**, **source-aware join placement**, **cost-based join ordering (dynamic programming and greedy heuristics)**, **hash joins**, **priority-queue scheduling of subqueries** and optionally **Bloom-filter semi-joins** to cut the data moved and the time taken. It then measures these gains against two baselines on a TPC-H-derived workload.

## Subject mapping at a glance

| ADBMS (database side) | ADSA (algorithms side) |
|---|---|
| Source registration, metadata & schema catalogue | Query graph (tables = nodes, join predicates = edges) |
| Schema mapping & integration (incl. MongoDB inference) | Graph traversal (connectivity, avoiding cross products) |
| SQL parsing, binding, validation | Dynamic programming over subsets for join order |
| Query decomposition into per-source subqueries | Greedy join ordering for many-table queries |
| Predicate / projection / aggregate pushdown | Hash tables: hash join, hash aggregation |
| Distributed and parallel query execution | Priority queue scheduling of subqueries |
| Cost & cardinality estimation, statistics | Bloom filters (probabilistic membership) |
| Execution logs, EXPLAIN / EXPLAIN ANALYZE | Time & space complexity analysis, empirical scaling |
