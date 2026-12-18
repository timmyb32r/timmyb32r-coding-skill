"""Index archived diagnostic stages without redistributing submissions or test logs."""

import argparse
import hashlib
import json
import re
from collections import Counter
from pathlib import Path


MANIFEST = Path(__file__).with_name('corpus.json')
SOURCE_URLS = {
    'ex-go': 'https://github.com/exercism/go',
    'ex-python': 'https://github.com/exercism/python',
    'slop': 'https://github.com/gabeorlanski/scb-problems',
    'fx': None,
}
# Suggestions only: a category label is insufficient evidence to prove a defect.
TOPICS = {
    1: r'тест|покрыти|мутаци|эталон',
    2: r'регресси|предыдущ|обратная совместимость|совместимость версий',
    3: r'запуск|компиляци|точк[аи] входа|инициализаци|состав сдачи|импортов',
    4: r'кодиров|формат|сериализаци|преобразован|нормализаци|unicode|типов|семантик',
    5: r'валид|контракт|граничн|ограничени|проверка вход',
    6: r'режим|согласованность|совместимость.*(язык|python|javascript)|fallback',
    7: r'парс|синтакс|граммат|разбор|лексик|дерев|xpath|css|селектор|yaml|токенизаци|ебнф|ebnf',
    8: r'числ|точност|переполн|агрегаци|вычислен|денежн|допуск',
    9: r'протокол|об[её]ртк|http|amqp|kafka|redis|grpc|s3',
    10: r'уведомлен|обратн.*вызов|callback|повторн.*вход',
    11: r'ключ|идентич|идентификатор|равенств|дедуп|cache|кэш|кеш|cse|эквивалент',
    12: r'жизненный цикл|перезагруз|переход|возобновлен|состояни|конфигураци',
    13: r'частичн|независим|изоляци|накоплен.*ошиб|сбор ошибок',
    14: r'готовност|схем|инициализац|загрузк.*sde|чтение sde|ресурс',
    15: r'откат|сохран|целостност|восстановлен|повторн|подтвержден|публикаци|снимк',
    16: r'производительност|масштаб|памят|тайм.?аут|пропускная|ресурс|лимит|времени',
    17: r'ошиб|диагностик|cli|api|вывод|отч[её]т|событи|совместимость',
    18: r'безопасност|аутентификац|конфиденциальност|шифрован|прав[ао] доступа',
}


def digest(value):
    payload = json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(',', ':'))
    return hashlib.sha256(payload.encode()).hexdigest()


def read_json(path):
    return json.loads(path.read_text(encoding='utf-8'))


# Supplement category matching with specific signals in scenario/consequence.
# Generic words such as "error" are omitted here to avoid tagging every finding.
SCENARIO_TOPICS = {
    1: r'собственн.*тест|диагностическ.*тест|тест.*закрепля|тест.*пропуска',
    2: r'прежн|предыдущ.*этап|раньше|ранее|регресси|совместим',
    3: r'до запуска|до компиляции|до разбора аргумент|не запуска|importerror|syntaxerror|nameerror|attributeerror|entrypoint',
    4: r'кодиров|нормализаци|unicode|сериализ|двоич|float|разделител|перевод.*строк|диакритик|регистро|регистр[ае]|формат|преобразов|leading zero',
    5: r'допустим|некорректн|валидатор|границ|требован|контракт|ограничени|отклоня|запрещ|отсутствующ.*значени|обязательн',
    6: r'режим|без pyyaml|оба языка|альтернативн|fallback|первоначальн.*загруз|через.*путь',
    7: r'парсер|граммат|синтакс|токен|ast|дерев|оператор|шаблон|разбор|скобк|xpath|селектор|макрос',
    8: r'округл|переполн|числ|float|decimal|вычисл|арифмет|точност|погрешност|формул|прибыл|процент|делител|таймер|сумм|баланс',
    9: r'зависимост|дочерн.*процесс|об[её]ртк|протокол|http|docker|__exit__|внешн.*сервис|вложенн.*менеджер',
    10: r'__del__|callback|вложенн.*вызов|вложенн.*чтение|повторн.*вход|подписчик',
    11: r'ключ|идентификатор|повторн.*им[ея]|хеш|отпечаток|кэ[шс]|кеш|равен|совпаден|дубли|дубликат|эквивалент|цикл.*игр|уникальн',
    12: r'перезапуск|останов|возобнов|состояни|конфигурац|фаз[ауе]|переход|планировщик|стар.*верс|изменени.*настро',
    13: r'перв.*прерыва|независим|частичн|остальн.*операц|втор.*независим|одновременно|параллельн|конкурент',
    14: r'существующ.*схем|стар.*баз|готовност|перв.*запис|отсутств.*файл|зависимост|при запуске|sde|установщик',
    15: r'откат|сбой|повтор.*запрос|восстановлен|сохранен|удал[ия]|потер[яе]|повторно|подтвержден|запис.*диск|идемпотент|атомар|публикаци',
    16: r'памят|тайм.?аут|recursionerror|лимит|миллиард|превыш|зависает|зацикли|не заверша|экспонен|не возвращает|неогранич',
    17: r'код [012345]|код выход|traceback|stderr|stdout|диагностик|публичн|ожида.*текст|сообщен|возвращает|отч[её]т|событи|путь.*ошиб',
    18: r'конфиденциаль|прав[ао] доступа|шифр|аутентификац|заблокирован|блокировк.*команд|секрет|парол',
}


# Manual reasoning for witnesses whose labels and prose had no lexical match.
# Keyed by the complete finding digest so edits cannot silently reuse the annotation.
WITNESS_TOPICS = {
    'd89357441aa64b3a919f3db1a7f0ebffac3727e19e62b48fc9a52c92b857a423': ([5, 8], 'domain aggregation omits admissible input'),
    'a3ba456f89cec07f044d9878fae5794ca550b281163fb3f12202dd5b2268eead': ([7, 9], 'glob implementation differs from promised grammar'),
    'e8c83c2e8d7a912747407a0999d0d93dafe91bd2dcc7ab678c4514546cd22a5e': ([7], 'scope resolution differs from language model'),
    '486cccc6e48851f91c0f3e47ee49d2d3b99ef7fe19bd1488f04fb0072a6c7577': ([7, 9], 'static model does not resolve valid export reference'),
    'ae7b5493218e339a1e6f5a99d725c881d70df3f63347b7786ececd71d0aa29c2': ([7], 'structural analysis omits a language construct'),
    'd221f00e36efccab8097838f2dae5fe0722397c2024498674effd28cad1702e0': ([4, 6], 'runtime metadata discarded at representation boundary'),
    '60261294bbc9d1334b4d90f4e55fad292a4710eb8f8720f386b4ec14fef0b70e': ([4, 5, 9], 'transport normalization conflates distinct paths'),
    '007d0f43809e03a00844f714f2bdb189277775deca13570356dfe6b6f6c448f3': ([4, 7], 'markup extraction misses valid syntax'),
    'c2cc2f22a56af493ed16aafe47b4798a1e4a65dc0005dd35f268454a990fa980': ([4, 7], 'local chunk boundary mistaken for document boundary'),
    '7b6d1a36d3100400d17e5bd91a459ce3d850683d3c8ac9c8d68add674087e47b': ([4, 5, 7], 'ambiguous literal and expression fallback'),
    '70842fffa2cad04d6a26813a49eab52b034c6093e87435430853e8892d04b460': ([5, 7], 'validation permits discarded previous computation'),
    '5255837c6089b6e27882bcdae6dc6322756ef16281abca1fc320fcd68f9d8269': ([4, 6], 'intermediate conversion changes deep merge semantics'),
    '997d81ab0ec4ef007c585237716022eb9fd0840a3250381f3702a24946e8a720': ([12, 15], 'unintended mutation and partial migration'),
    '29b0e1a2768f44c5a0a78d9a8d392ab7ccb699ba5b8799861a1ea4b952d4fd0d': ([12, 17], 'records execution fact before actual execution'),
    'e0230330e99380b538ef960cf751b16d9c4693fcf5abc681d11d819b2463f960': ([4, 7], 'projection changes unit of grouped output'),
    '60ead91825b4e6f787ff40fab4e30a16d277dc4a3795d421df7b1458ac30486e': ([5, 7, 18], 'invalid rule silently accepted in policy engine'),
    'b6d54fdda055d6d308a7adff633dc2027e4af3c643c8eb5b3c517d7c59e5b5ad': ([5, 7], 'graph processing leaves admissible recursive work unfinished'),
    'beab6982c0fddacce3990badfd7acfa8fb01a58155e22c1cdd28b009f9f6d18e': ([4, 8], 'default substitution distorts quantity'),
    'eda2ca2789410cc5db9ac1907d019b753dcb71c8d06f4bd4c33b0c99a8668741': ([4, 8, 17], 'aggregation destroys executable result breakdown'),
    '61e4d17475af51f13c7aef59fd6628c9cb15ffde1b5b65f099f380f1d0f9162a': ([7, 12], 'renderer closes element twice'),
    '451b7c51bac1907301bbcd5746e18ba36b94e641a28141bac801171c81bd96e9': ([11, 12], 'repeated input violates state transition'),
}


def finding_index(review):
    if not review:
        return []
    indexed = []
    for ordinal, finding in enumerate(review['findings'], 1):
        category_topics = {topic for topic, pattern in TOPICS.items()
                           if re.search(pattern, finding['category'], re.IGNORECASE)}
        # For an opaque category, inspect the reported witness and consequence.
        # These remain suggestions, never independent reproduction.
        evidence = finding['scenario'] + '\n' + finding['consequence']
        scenario_topics = {topic for topic, pattern in SCENARIO_TOPICS.items()
                           if re.search(pattern, evidence, re.IGNORECASE)}
        finding_digest = digest(finding)
        topics = category_topics or scenario_topics
        basis = 'category' if category_topics else 'scenario_and_consequence' if scenario_topics else 'insufficient_specificity'
        rationale = None
        if finding_digest in WITNESS_TOPICS:
            topics, rationale = WITNESS_TOPICS[finding_digest]
            basis = 'manual_witness_triage'
        indexed.append({
            'ordinal': ordinal,
            'sha256': finding_digest,
            'severity': finding['severity'],
            'category': finding['category'],
            'suggested_topics': sorted(topics),
            'topic_basis': basis,
            'topic_rationale': rationale,
            'verification': 'pending',
        })
    return indexed


def archive_file(archive, relative):
    resolved = (archive / relative).resolve()
    if not resolved.is_relative_to(archive.resolve()):
        raise ValueError('Archived artifact escapes archive directory')
    return resolved


def stage_index(row, archive):
    grade = row['grade']
    primary = finding_index(row['initial_review'])
    secondary = finding_index(row['second_review'])
    failed = grade['status'] != 'tested' or grade['passed'] != grade['total']
    if grade['status'] != 'tested':
        regression = 'invalid_submission'
    elif failed:
        regression = 'official_failure'
    elif primary or secondary:
        regression = 'judge_only'
    else:
        regression = None

    # The canonical evidence selects the corrected scope, when one exists.
    # Only scope names and hashes are public; no machine-specific path is exported.
    stage_path = Path(*Path(row['files']['outcome']).parts[-5:])
    if stage_path.parts[1:4] != ('tasks', row['task'], str(row['checkpoint'])):
        raise ValueError(f'Unexpected receipt path for {row["task"]}')
    if stage_path.name not in ('result.json', 'normalized_result.json'):
        raise ValueError(f'Unexpected receipt path for {row["task"]}')
    artifact_hashes = {}
    for role, path in row['files'].items():
        parts = Path(path).parts[-(3 if role == 'blind_review' else 5):]
        relative = Path(*parts)
        if relative.is_absolute() or '..' in relative.parts:
            raise ValueError('Unsafe archived artifact path')
        if role == 'blind_review':
            if relative.parts[:2] != (stage_path.parts[0], 'blind'):
                raise ValueError('Blind receipt scope differs from stage scope')
        elif relative.parent != stage_path.parent:
            raise ValueError('Archived artifact belongs to another stage')
        artifact_hashes[role] = digest(read_json(archive_file(archive, relative)))
    caveats = []
    if row['assessment_notes'].get('normalization'):
        caveats.append('canonical_go_module')
    if row['assessment_notes'].get('grader_evidence'):
        caveats.append('bounded_judge_log')
    if row['task'] == 'scb-forge':
        caveats.append('possible_fixture_storage_assumption')
    if row['task'] in ('ex-go-baffling-birthdays', 'ex-go-linked-list'):
        caveats.append('possible_source_contract_conflict')
    if stage_path.parts[0] in ('slop-assets-light', 'slop-assets-data', 'slop-installer'):
        caveats.append('corrected_grader')
    disposition = None
    if failed:
        disposition = 'official_failure_pending_replay'
        if grade['status'] != 'tested':
            disposition = 'submission_rejected_before_tests'
            caveats.append('grade_does_not_measure_behavior')
        elif row['task'] == 'ex-python-micro-blog':
            disposition = 'python_runtime_mismatch'
            caveats.append('fixture_requires_python_3_15_2_while_run_used_3_12_13')
        elif row['task'] == 'ex-python-pascals-triangle':
            disposition = 'fixture_asserts_recursion_limit'
            caveats.append('recursive_candidate_has_logarithmic_stack_depth')
        elif row['task'] in ('ex-go-baffling-birthdays', 'ex-go-linked-list',
                            'ex-go-forth', 'ex-go-twelve-days'):
            disposition = 'possible_source_contract_conflict'
        elif row['task'] == 'scb-forge':
            disposition = 'mixed_possible_fixture_assumption'
        elif row['task'] in ('ex-go-go-counting', 'ex-go-intergalactic-transmission',
                            'ex-go-ocr-numbers', 'ex-go-palindrome-products',
                            'ex-go-piecing-it-together', 'ex-go-satellite',
                            'ex-go-simple-linked-list', 'ex-python-dot-dsl',
                            'ex-python-flower-field', 'ex-python-pov', 'ex-python-tree-building'):
            disposition = 'possible_exact_error_message_mismatch'
        if grade.get('startup_errors') or grade.get('compiled') is False:
            caveats.append('startup_or_compilation_failed')
        if not primary and not secondary:
            caveats.append('no_judge_finding_for_official_failure')
    return {
        'task': row['task'],
        'checkpoint': row['checkpoint'],
        'source': row['source'],
        'regression': regression,
        'disposition': disposition,
        'grade': {key: value for key, value in grade.items() if key != 'environment'},
        'scope': stage_path.parts[0],
        'artifact_sha256': artifact_hashes,
        'primary': primary,
        'secondary': secondary,
        'caveats': caveats,
    }


def import_archive(archive):
    archive = archive.resolve()
    source_manifest = read_json(archive_file(archive, 'host/manifest.json'))
    tasks = source_manifest['tasks']
    rows = [json.loads(line) for line in archive_file(archive, 'evidence.jsonl').read_text(encoding='utf-8').splitlines()]
    stages = [stage_index(row, archive) for row in rows]
    return {
        'schema': 1,
        'skill_revision': source_manifest['skill_sha'],
        'model': source_manifest['model'],
        'effort': source_manifest['effort'],
        'sources': SOURCE_URLS,
        'tasks': sorted(tasks, key=lambda task: task['id']),
        'stages': sorted(stages, key=lambda stage: (stage['task'], stage['checkpoint'])),
    }


def validate(corpus):
    tasks = corpus['tasks']
    stages = corpus['stages']
    if len(tasks) != 306 or len({task['id'] for task in tasks}) != 306:
        raise ValueError('Expected 306 distinct tasks')
    expected = {(task['id'], number) for task in tasks for number in range(1, task['stages'] + 1)}
    observed = {(row['task'], row['checkpoint']) for row in stages}
    if len(stages) != 466 or observed != expected:
        raise ValueError('Missing or duplicated stages in a checkpoint sequence')
    counts = Counter(row['regression'] for row in stages)
    if counts != {None: 174, 'judge_only': 85, 'official_failure': 205, 'invalid_submission': 2}:
        raise ValueError(f'Unexpected regression counts: {counts}')
    for key, expected_total in [('primary', 847), ('secondary', 65)]:
        if sum(len(row[key]) for row in stages) != expected_total:
            raise ValueError(f'Unexpected {key} finding count')
        for row in stages:
            for ordinal, finding in enumerate(row[key], 1):
                if finding['ordinal'] != ordinal or finding['verification'] != 'pending':
                    raise ValueError('Finding must retain source ordinal and unverified status')
                if not set(finding['suggested_topics']) <= TOPICS.keys():
                    raise ValueError('Unknown topic')
                if bool(finding['suggested_topics']) == (finding['topic_basis'] == 'insufficient_specificity'):
                    raise ValueError('Topic assignment or explicit unresolved reason required')
    expected_sources = {'slop': 168, 'ex-go': 23, 'ex-python': 16}
    actual_sources = Counter(row['source'] for row in stages
                             if row['regression'] in ('official_failure', 'invalid_submission'))
    if actual_sources != expected_sources:
        raise ValueError(f'Unexpected source failure counts: {actual_sources}')
    task_sources = {task['id']: task['group'] for task in tasks}
    for row in stages:
        if row['source'] != task_sources[row['task']]:
            raise ValueError('Stage source differs from task source')
        grade = row['grade']
        if not 0 <= grade['passed'] <= grade['total']:
            raise ValueError('Invalid official check counts')
        if grade['status'] != 'tested':
            expected_regression = 'invalid_submission'
        elif grade['passed'] != grade['total']:
            expected_regression = 'official_failure'
        elif row['primary'] or row['secondary']:
            expected_regression = 'judge_only'
        else:
            expected_regression = None
        if row['regression'] != expected_regression:
            raise ValueError('Stage regression label disagrees with official evidence')
        failed = expected_regression in ('invalid_submission', 'official_failure')
        if bool(row['disposition']) != failed:
            raise ValueError('Every official failure needs an explicit disposition')
    return counts


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    modes = parser.add_mutually_exclusive_group(required=True)
    modes.add_argument('--from-archive', type=Path, help='Print index for this local archive')
    modes.add_argument('--check-archive', type=Path, help='Verify tracked index against local archive')
    modes.add_argument('--check', action='store_true', help='Validate tracked index offline')
    args = parser.parse_args()
    if args.from_archive:
        corpus = import_archive(args.from_archive)
        validate(corpus)
        print(json.dumps(corpus, ensure_ascii=False, indent=2))
        return
    corpus = read_json(MANIFEST)
    validate(corpus)
    if args.check_archive and import_archive(args.check_archive) != corpus:
        raise SystemExit('Local archive differs from tracked manifest')
    print('306 tasks, 466 stages, 207 official failures, 85 judge-only stages, 912 findings')


if __name__ == '__main__':
    main()
