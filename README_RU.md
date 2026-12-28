# PriceGenerator 2.3.311

![Алиса на обложке PriceGenerator, генератора котировок Fuzzy Technologies.](https://fuzzy-technologies.com/PriceGenerator/docs/assets/pricegenerator-product-card.webp)

[English](https://fuzzy-technologies.com/PriceGenerator/) · [Русский](https://fuzzy-technologies.com/PriceGenerator/ru/) · [Быстрый старт](https://fuzzy-technologies.com/PriceGenerator/ru/quick-start/) · [Справочник Python API](https://fuzzy-technologies.com/PriceGenerator/api/2.3.311/ru/)

PriceGenerator генерирует котировки для тестирования торговых программ. Задайте начальную цену, интервал свечи и волатильность, чтобы получить свечи и объём в CSV. Один и тот же ряд можно использовать после каждой правки программы, а несколько разных рядов — загрузить в свой тестер и сравнить результаты стратегии.

## Что можно попробовать

- **Проверить импорт котировок.** Подготовьте CSV из 240 свечей. Загрузите его до и после изменения импортёра, затем сравните даты, цены и объёмы. [Получить тестовый файл](https://fuzzy-technologies.com/PriceGenerator/ru/quick-start/)
- **Проверить индикатор.** На графике с `--analysis` включите две скользящие средние и посмотрите, на каких свечах появляются их первые значения. [Открыть график с индикаторами](https://fuzzy-technologies.com/PriceGenerator/ru/reference/#charts)
- **Проверить стратегию при разном движении цены.** Смоделируйте 32 ряда при одинаковых настройках. Для каждого запустите свой тестер с теми же правилами входа и выхода. [Пример Монте-Карло](https://fuzzy-technologies.com/PriceGenerator/ru/experiments/#monte-carlo)
- **Сравнить модель с рынком.** В примере BTC/USD модель настроили по сентябрьским торгам на Bitstamp и проверили на октябрьских. Все 16 прогонов уложились в допуски по волатильности и среднему часовому объёму. Но на бирже объём менялся от часа к часу, а в модели оставался постоянным. [Результаты эксперимента](https://fuzzy-technologies.com/PriceGenerator/ru/experiments/#bitstamp)

**Скорость генерации.** На ноутбуке с Windows и Intel Core i9-12900H движок PCG64 сгенерировал миллион минутных свечей за **0,82 с**. Это в **3,78 раза** быстрее версии 2.2.1. Вместе с записью CSV потребовалось **4,72 с**. Здесь указаны медианы пяти запусков для каждого варианта. [Сравнить три компьютера](https://fuzzy-technologies.com/PriceGenerator/ru/experiments/#rng-benchmark) · [Посмотреть и скачать все 32 траектории из примера](https://fuzzy-technologies.com/PriceGenerator/ru/experiments/#paths)

## Попробуйте терминал 2.3

Установите пакет в чистое виртуальное окружение с CPython 3.13–3.15.

```sh
python -m pip install "pricegenerator[terminal-png,fuzzy]==2.3.311"
python -m pricegenerator.workbench --preview png
```

Клавишей **Tab** перейдите в **RNG engine**, выберите `pcg64` стрелками и **Enter**. Нажмите **F2** для предпросмотра, **F3** для записи CSV и манифеста, **F4** для интерактивного HTML. **F1** открывает справку, **Ctrl+Q** завершает работу.

**F5** сохраняет настройки в `scenario.preset.json`. Измените seed, затем нажмите **F6** и **F2**, чтобы вернуть настройки и обновить график. Этот же файл можно передать команде `generate --config`.

Для `regime_v2` и `regime_v3` по умолчанию выбран Python. Добавьте `--rng-engine pcg64` к команде `generate` или `monte-carlo`. Для постоянной настройки сохраните `{"rng_engine":"pcg64"}` в `fast.json` и передайте `--config fast.json` любой из этих команд или терминалу. Явный аргумент CLI имеет приоритет над JSON. В Python укажите `GenerationConfig(rng_engine="pcg64")`. При смене движка тот же seed даёт другой ряд. Сохраните манифест для повтора.

[Руководство по терминалу](https://fuzzy-technologies.com/PriceGenerator/ru/preview-2-3/) · [PriceGenerator 2.3.311](https://fuzzy-technologies.com/PriceGenerator/ru/release-2-3/) · [Демо](https://fuzzy-technologies.com/PriceGenerator/docs/assets/preview-2-3/terminal-tour.mp4) · [Замеры на Linux и Windows](https://fuzzy-technologies.com/PriceGenerator/ru/experiments/#rng-benchmark)

**Промпт для ИИ-агента**

> В пустой папке запусти установленный PriceGenerator 2.3.311 через CLI. Сгенерируй 160 минутных свечей regime_v3 с seed 42 и PCG64. Сохрани CSV и манифест. Повтори по 37 свечей за шаг. Сравни CSV побайтно и сообщи о расхождениях. Сохрани HTML без запуска браузера. Выведи версию пакета, движок, число строк и пути к файлам.

## Установка

Для PriceGenerator 2.3.311 нужен CPython 3.13, 3.14 или 3.15. Для Python 3.10–3.12 последняя совместимая версия — `pricegenerator==2.2.1`.

Базовой установки [PriceGenerator 2.3.311](https://pypi.org/project/pricegenerator/2.3.311/) достаточно для CSV, интерактивного HTML и SVG. Для прямого экспорта в PNG и JPEG установите дополнение `export`.

```bash
python -m pip install pricegenerator==2.3.311
python -m pip install "pricegenerator[export]==2.3.311"  # Для экспорта в PNG и JPEG.
```

[PriceGenerator 2.2.1 на PyPI](https://pypi.org/project/pricegenerator/2.2.1/) · [Что нового в 2.2.1](https://fuzzy-technologies.com/PriceGenerator/ru/release-2-2/) · [Предыдущие выпуски](https://github.com/Fuzzy-Technologies/PriceGenerator/releases)

## Сгенерировать свечи и записать CSV

```python
from pricegenerator import Generate, GenerationConfig, ReadCSV, WriteCSV

config = GenerationConfig(seed=0, horizon=240, volatility=0.01)
prices = Generate(config)
WriteCSV(prices, "prices.csv", volume_as_count=True)
restored = ReadCSV("prices.csv")
```

Время начала ряда по умолчанию фиксировано и задано в UTC. Начальное значение генератора случайных чисел задаёт `seed`. Ноль — обычное допустимое значение. При тех же настройках в том же окружении вы получите те же свечи. У каждого вызова свой генератор случайных чисел. Чтобы поменять параметры, создайте новую конфигурацию.

Стандартная модель `regime_v3` записывает объём целым числом в условных единицах активности. Для повторения старых сценариев с дробным объёмом доступна `model="regime_v2"`. [Как строится следующая свеча и чем отличается алгоритм 1.4.93](https://fuzzy-technologies.com/PriceGenerator/ru/scenario-guide/)

Таблица OHLCV содержит шесть столбцов: `datetime,open,high,low,close,volume`. Время открытия хранится в UTC с наносекундной точностью. Цены и объём имеют тип `float64`. Если источник записал время без смещения, укажите исходный часовой пояс. Функция `ValidateOHLCV` возвращает проверенную копию таблицы. С её помощью можно также проверить интервал между свечами и пропуски. [Формат CSV](https://fuzzy-technologies.com/PriceGenerator/ru/reference/#csv)

## Повторить прогон и посмотреть результат

```python
import json
from pricegenerator import Analyze, Chart, CreateManifest, Indicators, Replay

manifest = CreateManifest(config, prices)
with open("scenario.json", "w", encoding="utf-8") as stream:
    json.dump(manifest, stream, allow_nan=False, indent=2)
replayed = Replay(manifest)
statistics = Analyze(prices).ToDict()
indicators = Indicators(prices).ToDict()
chart_path = Chart(prices, "chart.html", analysis=True, view=False)
```

Сохраните вместе с CSV файл `scenario.json`. Это манифест — запись настроек модели, версии пакета, генератора случайных чисел и окружения. В нём также есть контрольные суммы сценария и самих свечей. По умолчанию `Replay` проверяет совпадение окружения. Чтобы проверить воспроизводимость в другом окружении, передайте `strict_environment=False`. При повторе проверяются версия пакета и контрольные суммы. Поддерживаемые манифесты 2.2.1 тоже можно повторить с движком Python.

`Analyze` рассчитывает статистику, `Indicators` — технические индикаторы. Исходная таблица сохраняется. Если показатель не определён, в отчёте будет указана причина. [Статистика ряда и просадка цены](https://fuzzy-technologies.com/PriceGenerator/ru/reference/#analysis)

`Chart(prices)` открывает интерактивный график в браузере. Его можно просматривать без интернета. С параметром `view=False` файл сохранится без открытия браузера. Расширение файла определяет формат, а `analysis=True` добавляет индикаторы и статистику. В Jupyter используйте `DisplayChart(prices)`. При необходимости установите дополнение `notebook`. [Управление графиком](https://fuzzy-technologies.com/PriceGenerator/ru/reference/#charts)

## Те же операции из командной строки

```bash
pricegenerator generate --seed 0 --horizon 240 --output prices.csv --manifest scenario.json
pricegenerator replay scenario.json --output replay.csv
pricegenerator validate prices.csv --timeframe-seconds 3600 --no-gaps
pricegenerator analyze prices.csv --output statistics.json
pricegenerator chart prices.csv --output chart.html --no-view --analysis
```

**Как включить индикаторы.** Укажите `--analysis` при создании HTML или `analysis=True` при вызове `Chart` из Python. Откройте `chart.html` и выберите в разделе **Indicators** полосы Боллинджера (**Bollinger bands**) или скользящие средние (**SMA 50 / 200**). Для средней за 200 периодов потребуется не менее 200 свечей. **Midpoint** отмечает середину между максимумом и минимумом каждой свечи. В списке есть также HMA, VWMA, PSAR, Alligator и Zig-Zag. Отдельную линию можно отключить в **Individual series**.

Колёсико меняет масштаб. **Box zoom** увеличивает выделенный участок, **Light theme** включает светлую тему, **Export PNG** сохраняет видимые свечи и объёмы с выбранными индикаторами. В разделе **Detailed statistics** находится подробная статистика.

![Часовые свечи с полосами Боллинджера и средними за 50 и 200 часов. Под графиком видны объёмы.](https://fuzzy-technologies.com/PriceGenerator/docs/assets/pricegenerator-chart-analysis.webp)

Если команда `pricegenerator` недоступна по имени, используйте `python -m pricegenerator`. Параметры генерации можно сохранить в JSON и передать через `--config`. Значения, явно заданные в командной строке, заменяют соответствующие значения в файле. CLI проверяет названия параметров, числовые значения, однозначность времени и пути к файлам.

В версии 2.1 появились команды для многократного моделирования по методу Монте-Карло и повторения отдельных траекторий. На CPython 3.13–3.15 дополнительно доступна нечёткая оценка состояния рынка. [Эксперименты](https://fuzzy-technologies.com/PriceGenerator/ru/experiments/#monte-carlo) · [Нечёткая диагностика](https://fuzzy-technologies.com/PriceGenerator/ru/reference/#research)

В ветке 2.x изменились класс генератора, команды запуска и вызовы для построения графиков. [Как перенести скрипты с 1.4.93](https://fuzzy-technologies.com/PriceGenerator/ru/migration/)

## Сравнить два ряда свечей

`pricegenerator compare` сравнивает два ряда OHLCV с одинаковым интервалом свечи. В отчёте приводятся показатели обоих рядов, их контрольные суммы и результаты проверки по заданным допускам. В готовом примере можно сгенерировать оба ряда, повторить эксперимент и построить график с разбросом цен по 32 траекториям. [Сравнить CSV](https://fuzzy-technologies.com/PriceGenerator/ru/experiments/#compare) · [Повторить весь эксперимент](https://fuzzy-technologies.com/PriceGenerator/ru/experiments/#bundle)

## Разработка и расширения

```bash
python -m pip install -r requirements.txt
python -m pytest -q tests
```

Инструкции для разработчиков собраны в `AGENTS.md` в корне репозитория. [Справочник Python API](https://fuzzy-technologies.com/PriceGenerator/api/2.3.311/ru/) · [Сборка пакета](https://fuzzy-technologies.com/PriceGenerator/ru/reference/#packaging) · [Проверка модели](https://fuzzy-technologies.com/PriceGenerator/ru/reference/#validation)

В Python доступны экспериментальные модули `pricegenerator.calibration`, `pricegenerator.evaluation`, `pricegenerator.extended_models` и `pricegenerator.registry` для оценки параметров, сравнения с историей и работы с другими моделями. Большие ряды можно генерировать и записывать по частям с помощью `GenerateChunks` и `WriteCSVChunks`.

[Репозиторий](https://github.com/Fuzzy-Technologies/PriceGenerator) · [Задачи](https://github.com/Fuzzy-Technologies/PriceGenerator/issues) · [Лицензия Apache-2.0](https://github.com/Fuzzy-Technologies/PriceGenerator/blob/v2.3.311/LICENSE)
