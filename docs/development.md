# Разработка

[Главная](../README.md) · [Запуск](usage.md) · [Windows](windows.md) · [Протокол](protocol.md)

Проект использует Python 3.11+ и `uv`. Зависимости и команды установки описаны в [`pyproject.toml`](../pyproject.toml), разрешённые версии зафиксированы в [`uv.lock`](../uv.lock). Установить окружение со всеми опциями:

```console
uv sync --locked --all-extras
```

`Pillow` нужен только при записи PNG (`labels`), `pyserial` — при открытии последовательного порта (`serial`). Ruff и ty входят в группу `dev`.

## Структура пакета

| Файлы | Роль |
| --- | --- |
| [`cli.py`](../src/shtrih_print_emulator/cli.py) | Аргументы запуска, настройка журнала, подключение консоли и транспорта |
| [`udp.py`](../src/shtrih_print_emulator/udp.py), [`serial_transport.py`](../src/shtrih_print_emulator/serial_transport.py), [`wire.py`](../src/shtrih_print_emulator/wire.py) | Кадры, квитирование, повтор ответа и таймауты |
| [`scale.py`](../src/shtrih_print_emulator/scale.py), [`catalog.py`](../src/shtrih_print_emulator/catalog.py) | Разбор команд и состояние устройства, SQLite |
| [`weighing.py`](../src/shtrih_print_emulator/weighing.py), [`keyboard.py`](../src/shtrih_print_emulator/keyboard.py), [`display.py`](../src/shtrih_print_emulator/display.py), [`scanner.py`](../src/shtrih_print_emulator/scanner.py), [`profiles.py`](../src/shtrih_print_emulator/profiles.py) | Взвешивание, клавиатура, дисплей, сканер и различия исполнений |
| [`printer.py`](../src/shtrih_print_emulator/printer.py), [`label_layout.py`](../src/shtrih_print_emulator/label_layout.py), [`label_png.py`](../src/shtrih_print_emulator/label_png.py), [`barcodes.py`](../src/shtrih_print_emulator/barcodes.py) | Печать, шаблоны, штрихкоды и вывод в PNG |
| [`tests/`](../tests/) | Тесты обмена и состояния на `unittest`, без физических устройств |

Оба транспорта передают тело запроса в `Scale.execute()`. Кадрирование, подтверждения и повторы обрабатывает транспорт; проверку параметров и изменение состояния — модель устройства. Поэтому изменение команды нужно проверять через тот транспорт, которым будет пользоваться клиент. Например, повтор сохранённого ответа на печать, запись или изменение итогов не должен выполнять команду второй раз.

`--layout` использует ту же проверку пустой базы, что и команда `D5h`. `--ignore-plu-message` применяется при записи отдельного ПЛУ и каждой записи пакета `55h` в общем обработчике `Scale.write_product()`. Входящий `message` в трассировке `--log-payload` остаётся исходным; если при сохранении ссылка обнулена, это видно в отдельной строке журнала.

## Проверки

Из корня репозитория:

```console
uv lock --check
uv run ruff check src tests
uv run ruff format --check src tests
uv run --all-extras ty check src tests
uv run python -B -m unittest discover -s tests -t . -v
uv build
```

`ty` запускается с обеими опциональными зависимостями, чтобы проверить импорты PNG-рендера и последовательного транспорта. `uv build` собирает wheel и исходный архив в `dist/`. Для проверки обеих точек входа:

```console
uv run shtrih-print-emulator --help
uv run python -m shtrih_print_emulator --help
```

Автоматические тесты не заменяют [прогон фирменного ПО на Windows](windows.md). При проверке совместимости записывайте отдельно версию драйвера, транспорт, код команды и результат, особенно если поведение расходится со спецификацией или зависит от исполнения.
