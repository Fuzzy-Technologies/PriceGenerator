# Evidence behind Bulls/Bears equilibrium

`DirectionalEvidence` exposes the two [Bulls/Bears inputs](directional-pressure-design.md)
on the same trailing window. Each input divides the sum of its signed changes
by their total absolute movement. The result retains whether either sequence
moved within that window. When the input balances have opposite signs,
`opposition` is the smaller absolute balance. Otherwise it is 0. This
quantity describes simultaneous evidence pointing in opposite directions.

`same_move_origins` is true if every bar opens exactly at the preceding
close. In that case the input sequences coincide. A false value identifies a
difference in the origins and does not establish statistical independence.

A window includes one change and one body per observed bar, including the
change across a session closure. The timestamp is the final bar's UTC
timestamp. The first ten rows of the default profile have unavailable
observations. Where a move exceeds the finite numeric range, the affected
balance, its movement flag and opposition are unavailable.

| Close moves    | Bodies         | Path balance | Body balance | Opposition | Either moved | Bulls/Bears |
| -------------- | -------------- | -----------: | -----------: | ---------: | ------------ | ----------: |
| 0, 0, 0, 0     | 0, 0, 0, 0     | 0            | 0            | 0          | No           | 0           |
| +1, −1, +1, −1 | +1, −1, +1, −1 | 0            | 0            | 0          | Yes          | 0           |
| 0, 0, 0, +5    | 0, 0, 0, −5    | +1           | −1           | 1          | Yes          | 0           |
| +1, +1, +1, +1 | +1, +1, +1, +1 | +1           | +1           | 0          | Yes          | +0.75       |

In the opposing case, the last bar opens at 110 after a previous close of
100 and closes at 105. The change between closes is +5. The body is −5.
The opposed inputs balance to zero in the existing signed score. In the
alternating case each input cancels within its own window, while the flat
case contains no movement.

```python
from pricegenerator import ReadCSV
from pricegenerator.directional_evidence import DirectionalEvidence

print(DirectionalEvidence(ReadCSV("prices.csv")).tail())
```

## Почему Bulls/Bears показывает равновесие

Функция показывает входы существующей оценки Bulls/Bears, наличие движения
и меру противоречия признаков. Если балансы имеют разные знаки, мера
равна меньшему из их модулей. При одинаковых знаках и при нулевом балансе
хотя бы одного признака она равна нулю.

Когда открытие каждой свечи равно предыдущему закрытию, оба признака
используют один и тот же ряд движений. При разрыве после закрытия 100 свеча
может открыться на 110 и закрыться на 105. Изменение между закрытиями равно
+5, а тело свечи равно −5. Эти вклады дают нулевую оценку Bulls/Bears,
хотя мера противоречия равна 1. При постоянной цене и при чередовании
равных разнонаправленных движений оба баланса тоже равны нулю. Наличие
движения помогает различить эти два случая.
