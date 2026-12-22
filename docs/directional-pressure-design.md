# Directional Bulls/Bears pressure

**Selected for PriceGenerator 2.3.** [Task #213](https://github.com/Fuzzy-Technologies/PriceGenerator/issues/213) · [Русский](#направленное-давление-быков-и-медведей)

## Representation

Use one signed balance on `[-1, 1]`. Negative values show bearish pressure,
zero is neutral, and positive values show bullish pressure. A zero line and
text labels make direction readable in either theme. An alternative is two
independent strengths on `[0, 1]` that can both be high when evidence conflicts.
The signed view was selected because one trace makes balance easier to read
and the tooltip can show which inputs conflict.

## Inputs and rules

Use the most recent 10 closed candles and the close immediately before the
window. Normalize each sum of signed moves by the sum of their absolute sizes
within the same window.

- **Close path efficiency** uses `close[i] - close[i-1]`. It measures how consistently price changes point in one direction.
- **Body balance** uses `close[i] - open[i]`. It measures whether candles finish above or below their own opens.

Both coordinates lie in `[-1, 1]`. A zero denominator yields a neutral input
of 0. A flat or exactly balanced window gives a score of 0. Opposite strong
inputs are also neutral, and the tooltip shows their individual values.
The first 10 bars and windows with a nonfinite measurement are unavailable.
Windows count observed candles, so path efficiency includes a change between
closes across a time gap. Body balance measures only intrabar moves.

For input `x`, use `max(-x, 0)` for bearish membership, `1 - abs(x)` for neutral
and `max(x, 0)` for bullish. Use max–min Mamdani inference and centroid
defuzzification through FuzzyRoutines. Five output triangles have peaks at
`−0.75`, `−0.35`, `0`, `0.35`, `0.75` and half-width `0.25` on `[-1, 1]`.

| Close path | Bearish bodies | Neutral bodies | Bullish bodies |
| ---------- | -------------- | -------------- | -------------- |
| Bearish    | Bears          | Weak bears     | Neutral        |
| Neutral    | Weak bears     | Neutral        | Weak bulls     |
| Bullish    | Neutral        | Weak bulls     | Bulls          |

## Fixtures

For a four-candle illustration, treat each arrow as one candle from open to
close. Give every observation candle a high–low range of 2 and volume of 20.
Supply an earlier baseline with mean range 1, mean volume 10, and last close
100. All examples have both Stress ratios equal to 2, so Stress is 0.75.

| Observation closes starting from 100 | Close path | Body balance | Directional centroid |
| ------------------------------------ | ---------- | ------------ | -------------------- |
| 101 → 102 → 103 → 104                | +1         | +1           | +0.75                |
| 99 → 98 → 97 → 96                    | −1         | −1           | −0.75                |
| 101 → 100 → 99 → 100                 | 0          | 0            | 0                    |
| 100 → 100 → 100 → 100                | 0          | 0            | 0                    |

## Pane and control

Place the keyboard-accessible **Stress | Bulls/Bears** switch in the chart
controls with one pressed button. Select Stress when the chart opens.
In Bulls/Bears, show **Bearish**, **Neutral** and **Bullish** axis labels at
`−1`, `0` and `+1`, with a zero guide. Label the active view in the legend.
The tooltip keeps its candle timestamp and shows the active score and two
inputs. Unavailable scores remain gaps. Preserve the time range and last
inspected candle time through the switch. Switching back restores the Stress
series and 0–1 axis. Embed both series in the offline HTML.

[Product decision](https://github.com/Fuzzy-Technologies/PriceGenerator/issues/213#issuecomment-7941818037)
on 22 December 2026 selected one signed line with zero at equilibrium. The
two-strength model is retained here as a design alternative.

## Направленное давление быков и медведей

**Принято для PriceGenerator 2.3.** [Задача #213](https://github.com/Fuzzy-Technologies/PriceGenerator/issues/213) · [English](#directional-bullsbears-pressure)

Используется одна линия баланса на шкале от −1 до +1. Отрицательные значения
показывают медвежье давление, ноль означает нейтральный баланс, положительные
значения показывают бычье давление. Две линии на шкале 0–1 могли бы показать
одновременно высокое давление в обе стороны. По одной линии проще читать
баланс, а противоречие исходных признаков видно в подсказке.

Используем последние 10 закрытых свечей и предшествующее закрытие. Для
направленности ряда суммируем изменения `close[i] − close[i−1]`, для баланса
тел — `close[i] − open[i]`. Каждую сумму делим на сумму модулей тех же
изменений внутри окна. Нулевой знаменатель даёт нейтральный вход 0. Первые
10 свечей и окна с неконечным результатом дают пропуск. Скачок между
зафиксированными закрытиями учитывается даже при разрыве времени. Баланс тел
учитывает движения внутри свечей.

Степени принадлежности для входа `x` равны `max(−x, 0)` для медвежьего,
`1 − abs(x)` для нейтрального и `max(x, 0)` для бычьего терма. Используется
вывод Мамдани max–min и центроид в FuzzyRoutines. Пики выходных треугольников
`−0,75`, `−0,35`, `0`, `+0,35`, `+0,75`, полуширина `0,25`. Согласованные
входы дают сильный результат, один нейтральный вход — слабый, противоположные
направления или два нейтральных входа — нейтральный. Входы видны в подсказке.

Для примера выше берём четыре свечи с диапазоном 2 и объёмом 20, после
опорного окна с диапазоном 1, объёмом 10 и последним закрытием 100. В каждом
ряду Stress равен 0,75. Растущий ряд даёт баланс +0,75, падающий −0,75,
возврат к 100 и плоский ряд дают 0. В таблице приведены закрытия и значения
обоих признаков.

Переключатель **Stress | Bulls/Bears** расположен над графиком и доступен
с клавиатуры. При открытии выбран Stress. При переключении обновляются
легенда, шкала, нулевая линия и два входа в подсказке. Интервал графика и
время последней просмотренной свечи сохраняются. При возврате восстанавливаются
исходная линия Stress и шкала 0–1. Обе серии входят в офлайн-HTML.

[Решение от 22 декабря 2026 года](https://github.com/Fuzzy-Technologies/PriceGenerator/issues/213#issuecomment-7941818037)
закрепляет одну знаковую линию с нулём в точке равновесия. Вариант с двумя
отдельными линиями оставлен для сравнения.
