# Close-path evidence for trend strength

`TrendPathEvidence` returns the absolute close-path efficiency used by
Bulls/Bears, aligned on two trailing windows of 10 and 30 observed bars by
default. Each window uses the close before its first bar to measure exactly
one close-to-close change per bar. The value is the absolute value of the
sum of changes divided by the sum of their magnitudes. Zero movement gives 0.
Values are in `[0, 1]`, and reversing the sign of every change preserves the
result. There is one series of close observations. Candle bodies would
duplicate it if each candle opened at the previous close.

The first 10 and 30 rows, respectively, lack a complete window. A difference
outside binary64 leaves windows that contain it unavailable. A time gap counts
the change between its two observed closes as one observation. The input
timestamps remain in UTC. Both windows end at the bar being reported.

```python
from pricegenerator import ReadCSV
from pricegenerator.trend_diagnostics import TrendPathEvidence

evidence = TrendPathEvidence(ReadCSV("prices.csv"), short_window=10, long_window=30)
print(evidence.tail())
```

In the fixtures below, each row starts at 100 and has 30 subsequent changes.
Each candle opens at the previous close.

| Changes                    | Short efficiency | Long efficiency | Absolute Bulls/Bears |
| -------------------------- | ---------------: | --------------: | -------------------: |
| Thirty +1                  | 1                | 1               | 0.75                 |
| Thirty −1                  | 1                | 1               | 0.75                 |
| Fifteen pairs of +3, −1    | 0.5              | 0.5             | 0.37134              |
| Fifteen +1 then fifteen −1 | 1                | 0               | 0.75                 |
| A +30 jump on bar 25       | 1                | 1               | 0.75                 |
| Thirty zero changes        | 0                | 0               | 0                    |

The first, third and fifth rows all finish at 130. The noisy path uses
twice the total movement of the steady path. The reversal shows a strong
recent move with no net movement over the longer window. The jump and steady
path are indistinguishable by both path efficiency and absolute Bulls/Bears
in these windows. A persistence score needs information about the order and
prevalence of nonzero moves. The [FuzzyRoutines temporal summaries task](https://github.com/Fuzzy-Technologies/FuzzyRoutines/issues/551)
tracks the generic run, transition and gap calculations for that step.

## Направленность пути цены

`TrendPathEvidence` вычисляет модуль направленности ряда закрытий на двух
окнах. По умолчанию используются 10 и 30 наблюдаемых свечей. Для первого
изменения в каждом окне берётся предшествующее закрытие. Модуль суммы
изменений делится на сумму их модулей. Диапазон от 0 до 1 сохраняется при
смене направления. Для постоянной цены результат равен нулю. Пока окно
не заполнено, значение отсутствует. При разрыве времени учитывается одно
изменение между двумя наблюдаемыми закрытиями.

Для запуска используйте пример Python выше. Плавный рост и единичный скачок
могут давать одинаковые значения в обоих окнах и одинаковый модуль
Bulls/Bears. Эти значения описывают направленность пути. Для оценки
устойчивости движения нужен порядок и число ненулевых изменений.
