## amber

```go
package till

import (
	"errors"
	"fmt"
)

var ErrNegativeCredit = errors.New("negative wallet balance")

// CheckError указывает на изменение, которое отклонила проверка.
// Через errors.As можно получить *CheckError, через errors.Is проверить причину.
type CheckError struct {
	Index int // Позиция в deltas, начиная с нуля.
	Err   error
}

func NewCheckError(index int, err error) *CheckError {
	return &CheckError{
		Index: index,
		Err:   err,
	}
}

func (e *CheckError) Error() string {
	return fmt.Sprintf("balance check failed at index %d: %v", e.Index, e.Err)
}

func (e *CheckError) Unwrap() error {
	return e.Err
}

type Wallet struct {
	credit int
}

// NewWallet принимает начальный остаток в копейках.
// Например, кошелёк с 25 рублями можно создать так:
//
//	wallet, err := NewWallet(2500)
func NewWallet(credit int) (*Wallet, error) {
	if credit < 0 {
		return nil, ErrNegativeCredit
	}
	return &Wallet{
		credit: credit,
	}, nil
}

// Apply передаёт в check каждый промежуточный остаток в копейках.
// При отрицательном остатке проверка не вызывается для этой позиции.
// Первая ошибка останавливает обработку. Остаток кошелька меняется
// только после успешной проверки всех изменений.
func (w *Wallet) Apply(deltas []int, check func(int) error) error {
	credit := w.credit
	for index, delta := range deltas {
		credit += delta
		if credit < 0 {
			return fmt.Errorf("delta at index %d: %w", index, ErrNegativeCredit)
		}
		if err := check(credit); err != nil {
			return NewCheckError(index, err)
		}
	}

	w.credit = credit
	return nil
}

// Credit возвращает остаток в копейках.
func (w *Wallet) Credit() int {
	return w.credit
}
```

## ivory

- `try (reader)` закрывает поток клиента после первой строки. Следующее чтение завершится ошибкой. Уберите `try` из `readTag`. Метод, который сам открывает файл, по-прежнему должен его закрывать.
- `catch` превращает ошибку чтения в конец потока. Добавьте к сигнатуре `throws IOException` и оставьте в теле `return Optional.ofNullable(reader.readLine());`. Тогда только `null` в конце потока даст пустой `Optional`, а пустая строка сохранится.

## sky

- `.ok()?` теряет причину сбоя чтения, поэтому сервис не сможет показать ошибку. Измените тип результата на `std::io::Result<Option<u8>>` и прочитайте файл через `let bytes = std::fs::read(path)?;`.
- `bytes[0]` вызывает панику на пустой заметке. Верните `Ok(bytes.first().copied())`. Тогда пустой файл даст `Ok(None)`, а первый байт непустого файла останется доступен после освобождения буфера.
