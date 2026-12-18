# ШТРИХ-ПРИНТ — эмулятор весов

`shtrih-print-emulator` — неофициальный локальный стенд для разработки и проверки интеграций с весами ШТРИХ-ПРИНТ без физического устройства. Эмулятор принимает команды протокола 1.6 через Ethernet/UDP или RS‑232C: можно загрузить каталог, подать виртуальную массу, рассчитать стоимость, напечатать этикетку в PNG и прочитать итоги продаж.

Источник описания обмена — спецификация компании «ШТРИХ-М» «Протокол обмена весов ШТРИХ-ПРИНТ», версия 1.6 (2017). Фирменные драйверы, утилиты и руководства в комплект эмулятора не входят.

## Быстрый старт

Эмулятор доступен на [PyPI](https://pypi.org/project/shtrih-print-emulator/) и требует Python 3.11 или новее. На Windows или Linux установите его в активированном виртуальном окружении Python:

```console
python -m pip install shtrih-print-emulator
shtrih-print-emulator --database scale.sqlite --console
```

Эмулятор слушает `127.0.0.1:1111` по UDP. В драйвере укажите **порт получателя `1111`**, отдельный **порт отправителя `2111`** и пароль `30` (на проводе — `0030`). Для первой проверки отключите синхронизацию UDP и широковещание. `scale.sqlite` сохраняет каталог и настройки между запусками; без `--database` они хранятся в памяти.

Введите `mass 1250`, чтобы подать нагрузку 1,250 кг, и `display`, чтобы посмотреть состояние. Для проверки загрузки товаров через фирменный драйвер см. [инструкцию для Windows](https://github.com/thegrayfoxxx/shtrih-print-emulator/blob/main/docs/windows.md).

### Загрузка товаров с сообщениями

Если драйвер передаёт ПЛУ со ссылками на дополнительные тексты, запустите эмулятор с новой или пустой базой и раскладкой `1`:

```console
shtrih-print-emulator --database loader.sqlite --layout 1
```

Раскладка сохраняется в файле базы. Если тексты не нужны, `--ignore-plu-message` позволяет принимать такие ПЛУ в раскладке `0`, обнуляя ссылки на сообщения. Отдельная загрузка текстов в раскладке `0` недоступна. Подробнее — в [руководстве по запуску](https://github.com/thegrayfoxxx/shtrih-print-emulator/blob/main/docs/usage.md#загрузка-плу-с-сообщениями).

### Установка через uv

Чтобы установить эмулятор как отдельную команду через [uv](https://docs.astral.sh/uv/getting-started/installation/):

```console
uv tool install shtrih-print-emulator
shtrih-print-emulator --database scale.sqlite --console
```

Чтобы добавить эмулятор в существующий проект на uv, выполните из корня этого проекта:

```console
uv add shtrih-print-emulator
uv run shtrih-print-emulator --database scale.sqlite --console
```

### Печать в PNG и последовательные порты

Опция `labels` нужна для печати в PNG, `serial` — для RS‑232C и последовательного сканера. Если нужны обе, используйте один из вариантов установки:

```console
python -m pip install "shtrih-print-emulator[labels,serial]"
uv tool install "shtrih-print-emulator[labels,serial]"
uv add "shtrih-print-emulator[labels,serial]"
```

Если нужна только одна опция, укажите её в квадратных скобках: `[labels]` или `[serial]`.

### Запуск из клона репозитория

Из корня клона:

```console
uv run shtrih-print-emulator --database scale.sqlite --console
```

Чтобы подключить опции при запуске из клона, добавьте `--extra labels` и/или `--extra serial` после `uv run`.

## Возможности

| Что нужно | Как запустить или проверить |
| --- | --- |
| Каталог ПЛУ, сообщения и пакетная загрузка | Для сообщений используйте `--layout 1` на пустой базе; сторонние Python-библиотеки не нужны |
| Взвешивание, тара, клавиатура и сумматор | `--console` — [команды стенда](https://github.com/thegrayfoxxx/shtrih-print-emulator/blob/main/docs/usage.md#операторская-консоль) |
| Обычные, итоговые и тестовые этикетки, EAN‑13 и EAN‑5 | Опция `labels`; запуск с `--labels-dir labels` |
| RS‑232C или сканер при основном обмене по UDP | Опция `serial`; запуск с `--serial-port` или `--scanner-port` |
| Несколько экземпляров и широковещательная загрузка | Отдельная база для каждого экземпляра; broadcast-приём доступен на Linux |

## Документация

- [Руководство по запуску](https://github.com/thegrayfoxxx/shtrih-print-emulator/blob/main/docs/usage.md) — параметры CLI, SQLite, виртуальная масса, печать, COM-порт и сканер.
- [Проверка в Windows](https://github.com/thegrayfoxxx/shtrih-print-emulator/blob/main/docs/windows.md) — TestLP, Loader, LabelEditor, 32-битный COM-драйвер и кодировка файлов.
- [Справочник по протоколу](https://github.com/thegrayfoxxx/shtrih-print-emulator/blob/main/docs/protocol.md) — кадры, пакетная загрузка, раскладки памяти, профили и коды ошибок.
- [Разработка](https://github.com/thegrayfoxxx/shtrih-print-emulator/blob/main/docs/development.md) — структура пакета, тесты, Ruff, ty и сборка.

### Что проверено

Установленный `DrvLP.dll` **1.1.8.550** на Windows загрузил блок из шести ПЛУ, две строки сообщения и шаблон этикетки. После перезапуска данные считались обратно. Отдельно проверены UDP-загрузка 1 200 ПЛУ, Linux PTY, сканер и декодирование сгенерированных EAN‑13/EAN‑5.

Для всех 142 уникальных кодов из таблицы протокола есть обработчики. Полная совместимость всех режимов и прошивок ещё не подтверждена: графические сценарии `Loader.exe` и `LabelEditor.exe`, драйвер через виртуальную COM-пару Windows и точное совпадение печати с реальными весами остаются непроверенными.

## Лицензия

Код и документация эмулятора распространяются под лицензией [MIT](https://github.com/thegrayfoxxx/shtrih-print-emulator/blob/main/LICENSE).
