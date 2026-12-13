## amber

```go
package till

import (
	"errors"
	"fmt"
)

var ErrNegativeCredit = errors.New("negative wallet balance")

type Wallet struct{ credit int }

// NewWallet creates a wallet with a balance in kopecks.
//
//	wallet, err := NewWallet(500)
func NewWallet(credit int) (*Wallet, error) {
	if credit < 0 {
		return nil, ErrNegativeCredit
	}
	return &Wallet{credit: credit}, nil
}

// CheckError identifies the first balance rejected by check.
type CheckError struct {
	Index int // Zero-based index in deltas.
	Err   error
}

func (e *CheckError) Error() string {
	return fmt.Sprintf("check failed at delta %d: %v", e.Index, e.Err)
}

func (e *CheckError) Unwrap() error { return e.Err }

// Apply checks each proposed balance in order and commits only if all pass.
// check must not modify the wallet.
func (wallet *Wallet) Apply(deltas []int, check func(int) error) error {
	credit := wallet.credit
	for i, delta := range deltas {
		credit += delta
		if credit < 0 {
			return ErrNegativeCredit
		}
		if err := check(credit); err != nil {
			return &CheckError{Index: i, Err: err}
		}
	}
	wallet.credit = credit
	return nil
}

func (wallet *Wallet) Credit() int { return wallet.credit }
```

## ivory

- `try (reader)` закрывает переданный поток после первой строки. Следующее чтение завершится ошибкой. Уберите `try` и оставьте закрытие клиенту. В методе, который сам открывает файл, сохраните try-with-resources.
- `catch` скрывает сбой чтения за тем же `Optional.empty()`, что и конец потока. Уберите `catch`, добавьте `throws IOException` и оставьте `return Optional.ofNullable(reader.readLine());`. Тогда только `null` от `readLine()` даст пустой результат.

## sky

- `.ok()?` теряет причину ошибки чтения. Сервис не сможет показать её пользователю. Смените тип результата на `std::io::Result<Option<u8>>` и читайте через `let bytes = std::fs::read(path)?;`.
- `bytes[0]` вызывает панику на пустой заметке. Верните `Ok(bytes.first().copied())`. Пустой файл даст `Ok(None)`, а файл с первым байтом 0 даст `Ok(Some(0))`.
