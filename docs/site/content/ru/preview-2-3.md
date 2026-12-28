---
layout: default
lang: ru
route: preview-2-3
title: "PriceGenerator 2.3 в картинках"
description: "Посмотрите свечи в терминале, выгрузите миллион строк и сравните два нечётких индикатора на одной свече."
permalink: /ru/preview-2-3/
---
# От терминала до графика

[Черновик релиза 2.3](release-2-3.md) · [Открыть 160 свечей и оба индикатора](https://fuzzy-technologies.com/PriceGenerator/docs/assets/preview-2-3/pricegenerator-2.3-demo.html) · [Посмотреть квантили 32 траекторий](https://fuzzy-technologies.com/PriceGenerator/docs/assets/preview-2-3/monte-carlo-32.html)

Запись сделана в Linux xterm с поддержкой Sixel. Поставьте видео на паузу для чтения или пролистайте снимки ниже. Ожидание при экспорте сокращено. Видео и GIF сняты до появления пресетов. Новые клавиши показаны на шаге 3.

<video controls playsinline preload="none" style="width:100%" poster="{{ '/docs/assets/preview-2-3/terminal-png.png' | relative_url }}" aria-label="Демонстрация терминала PriceGenerator">
  <source src="{{ '/docs/assets/preview-2-3/terminal-tour.mp4' | relative_url }}" type="video/mp4">
</video>

[MP4 · 21,6 с · без звука](https://fuzzy-technologies.com/PriceGenerator/docs/assets/preview-2-3/terminal-tour.mp4) · [GIF · 13 кадров](https://fuzzy-technologies.com/PriceGenerator/docs/assets/preview-2-3/terminal-tour.gif)

## 1. Откройте минутные свечи

В [рабочей копии 2.3 с пресетами](https://github.com/Fuzzy-Technologies/PriceGenerator/tree/b5925d369a42ca5a776d1b4f6939a4b39ee52143) создайте виртуальное окружение с CPython 3.13–3.15. Выполните команды из корня проекта. Сохраните параметры в `demo.json`.

```json
{"start":"2026-01-01T00:00:00Z","timeframe_seconds":60,"horizon":160}
```

```sh
python -m pip install ".[terminal-png,fuzzy]"
python -m pricegenerator.workbench --config demo.json --preview png
```

![Первые 48 из 160 свечей и объём в xterm](../../../assets/preview-2-3/terminal-png.png)

Текстовый режим работает и без Sixel. Если терминал не поддерживает Sixel, отсутствуют дополнительные зависимости или задана переменная `NO_COLOR`, вместо PNG появятся текстовые свечи.

![Те же 48 свечей в текстовом режиме](../../../assets/preview-2-3/terminal-text.png)

## 2. Выберите модель и движок

Откройте справку клавишей **F1** и вернитесь по **Esc**. Измените **Seed** с 0 на 42, оставьте `regime_v3` и переключитесь с Python на PCG64. Переходите между полями с помощью **Tab** и **Shift+Tab**. Выбирайте значения стрелками и **Enter**.

![Справка по клавишам F1](../../../assets/preview-2-3/terminal-help.png)

![Выбор модели regime_v2 или regime_v3](../../../assets/preview-2-3/terminal-model.png)

![Выбор PCG64 в списке RNG engine](../../../assets/preview-2-3/terminal-engine.png)

После правки терминал пометит прежний график как устаревший. Нажмите **F2**, чтобы заново построить первые 48 свечей.

![Обновлённый график PCG64 при seed 42](../../../assets/preview-2-3/terminal-pcg.png)

## 3. Сохраните настройки и выгрузите результат

В каталоге с правом записи оставьте в поле **Preset JSON** имя `scenario.preset.json`. Нажмите **F5**. В пресет попадут все настройки генерации, включая движок и параметры, которых нет в форме. Если файл уже есть, выберите другое имя и укажите его в команде ниже.

![В текстовом режиме F5 сохраняет параметры PCG64 в scenario.preset.json](../../../assets/preview-2-3/terminal-preset.png)

Измените **Seed** на 43. Нажмите **F6** и проверьте, что вернулось значение 42. Обновите график клавишей **F2**.

Убедитесь, что префикс `scenario` свободен. Нажмите **F3** для записи `scenario.csv` и манифеста `scenario.json`. Нажмите **F4** и откройте `scenario.html` локально. Для HTML доступно до 25 000 свечей.

![Подтверждение записи scenario.csv и scenario.json](../../../assets/preview-2-3/terminal-csv.png)

![Подтверждение записи scenario.html](../../../assets/preview-2-3/terminal-html.png)

## 4. Проверьте выгрузку миллиона свечей

Выберите свободный префикс, например `million`, введите `1000001` в поле **Candles** и нажмите **F2**. Начиная со 100 000 свечей подтвердите выгрузку вторым нажатием **F3**. После двух блоков появится оценка оставшегося времени. Клавиша **Esc** запрашивает отмену. В показанном прогоне незавершённых файлов не осталось.

![Запрос подтверждения большой выгрузки](../../../assets/preview-2-3/terminal-confirmation.png)

![Число записанных свечей и оценка оставшегося времени](../../../assets/preview-2-3/terminal-progress.png)

![После отмены можно вернуться к настройкам](../../../assets/preview-2-3/terminal-cancel.png)

Выйдите по **Ctrl+Q**. В том же каталоге заново сгенерируйте ряд по пресету и повторите записанный прогон по манифесту. Сравните все три CSV побайтно.

```sh
python -m pricegenerator generate --config scenario.preset.json --output from-preset.csv
python -m pricegenerator replay scenario.json --output repeat.csv
python -c "from pathlib import Path; assert Path('scenario.csv').read_bytes() == Path('repeat.csv').read_bytes() == Path('from-preset.csv').read_bytes()"
```

## Windows Terminal

В [Windows Terminal 1.25 с Sixel](https://github.com/Fuzzy-Technologies/PriceGenerator/issues/226#issuecomment-8129323045) рядом с формой видны первые 48 из 160 свечей. Для снимков из `020b77fc` использовали стартовую дату по умолчанию 1 января 2000 года, seed 42, минутный интервал и PCG64. Измените размер окна и обновите график клавишей **F2**.

![В окне 80×24 рядом с выбором движка помещается график PNG](../../../assets/preview-2-3/windows-terminal-80x24.png)

![В окне 120×32 для того же графика цены и объёма больше места](../../../assets/preview-2-3/windows-terminal-120x32.png)

Откройте интерактивный HTML, сохранённый по **F4**. **Если виден только один столбец объёма**, сдвиньте правую границу ползунка примерно до 02:23 UTC (90% этого ряда). Объём свечи в 02:38 UTC равен 3 982 858 при медиане 2 112. Когда пик уйдёт за пределы окна, станут видны меньшие столбцы. Для дополнительных индикаторов после **F3** выполните `python -m pricegenerator chart scenario.csv --output analysis.html --analysis --no-view`.

## Сравните два показателя на одной свече

Эти команды генерируют 160 синтетических минутных свечей с помощью PCG64 и сохраняют график, который открывается без интернета. Дополнение `fuzzy` включает панель индикаторов.

```sh
python -m pricegenerator generate --model regime_v3 --seed 42 --horizon 160 --rng-engine pcg64 --start 2026-01-01T00:00:00Z --timeframe-seconds 60 --output fuzzy-example.csv --manifest fuzzy-example.json
python -m pricegenerator chart fuzzy-example.csv --output fuzzy-diagnostics.html --theme dark --width 1220 --height 640 --title "Synthetic OHLCV · 1-minute candles" --no-view
```

Откройте локальный файл `fuzzy-diagnostics.html`. Перетащите правую границу ползунка примерно к отметке `02:31 UTC`, чтобы разглядеть более низкие столбцы объёма. Наведите курсор на свечу за `01:22 UTC` 1 января 2026 года.

Изначально выбран **Market Stress**. Средний диапазон последних 10 закрытых свечей оказался в **1,87 раза** больше среднего за предыдущие 50 свечей. Отношение среднего объёма к его опорному значению составило **0,93**. Оценка равна **0,458** по шкале от 0 до 1. Для первых 59 свечей данных ещё недостаточно.

![Market Stress на выбранной свече с двумя отношениями в подсказке и пропуском на начальном участке](../../../assets/preview-2-3/fuzzy-market-stress.png)

Выберите **Bulls/Bears**. Положение на оси времени и масштаб сохранятся. Индикатор учитывает баланс изменений между соседними закрытиями и баланс тел свечей. На этой свече оценка равна **−0,318** по шкале от −1 до +1. Отрицательные значения означают перевес медведей, положительные — перевес быков, а ноль — равновесие. У первых 10 свечей оценки ещё нет. Оба индикатора рассчитываются по закрытым свечам.

![Bulls/Bears на той же свече, линия ниже нуля и оценка −0,318](../../../assets/preview-2-3/fuzzy-bulls-bears.png)

[English](../en/preview-2-3.md)
