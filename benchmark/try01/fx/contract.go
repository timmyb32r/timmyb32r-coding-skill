package jobs

import (
	"context"
	"errors"
)

var (
	ErrStopped = errors.New("job service is not running")
	ErrBusy    = errors.New("job service is full")
)

type Service interface {
	Run(context.Context, string) error
}

type Backend interface {
	Run(context.Context, string) error
	Close() error
}

type Open func(context.Context) (Backend, error)

type Config struct {
	Limit int
}
