## amber

```go
package till

import (
	"errors"
	"fmt"
)

type Wallet struct {
	credit int
}

// NewWallet creates a wallet with the given credit in kopecks.
//
//	wallet, err := NewWallet(1250)
func NewWallet(initialCredit int) (*Wallet, error) {
	if initialCredit < 0 {
		return nil, errors.New("negative initial credit")
	}

	return &Wallet{credit: initialCredit}, nil
}

// Apply commits all deltas together. The check sees each tentative balance.
// It may read the original balance but must not mutate this wallet or deltas.
func (w *Wallet) Apply(deltas []int, check func(int) error) error {
	if len(deltas) > 0 && check == nil {
		return errors.New("missing credit check")
	}

	credit := w.credit
	for index, delta := range deltas {
		credit += delta
		if credit < 0 {
			return fmt.Errorf("negative credit at index %d", index)
		}
		if err := check(credit); err != nil {
			return fmt.Errorf("credit check failed at index %d: %w", index, err)
		}
	}

	w.credit = credit
	return nil
}

func (w *Wallet) Credit() int {
	return w.credit
}
```

## ivory

- `try (reader)` закрывает поток клиента после первой строки. Следующее чтение завершится ошибкой. Уберите `try (reader)` и оставьте закрытие потока клиенту. На одном потоке с `"A\nB\n"` три вызова должны вернуть `A`, `B` и пустой `Optional`.
- `catch` превращает ошибку чтения в конец потока. Добавьте к сигнатуре `throws IOException`, удалите `catch` и оставьте в теле `return Optional.ofNullable(reader.readLine())`. Тогда пустой `Optional` означает конец потока. Если `readLine()` бросает `IOException`, клиент должен получить то же исключение.

## sky

- `.ok()?` теряет причину ошибки чтения, поэтому сервис не сможет показать её пользователю. Измените тип результата на `std::io::Result<Option<u8>>` и читайте файл через `let bytes = std::fs::read(path)?;`. Для отсутствующего файла проверьте `Err` с `ErrorKind::NotFound` и сообщение пользователю.
- `bytes[0]` вызывает панику на пустой заметке. Верните `Ok(bytes.first().copied())`. Для пустого файла получится `Ok(None)`, для непустого — `Ok(Some(первый байт))`.
