package main

import (
	"context"
	"errors"
	"io"
	"net/http"
	"strings"
	"testing"
	"time"

	"github.com/teslamotors/vehicle-command/pkg/connector/inet"
)

const testVIN = "5YJ3E1EA1KF000002"

type roundTripFunc func(*http.Request) (*http.Response, error)

func (f roundTripFunc) RoundTrip(req *http.Request) (*http.Response, error) { return f(req) }

func TestWakeDoesNotAcceptStillOfflineVehicle(t *testing.T) {
	previous := http.DefaultTransport
	http.DefaultTransport = roundTripFunc(func(req *http.Request) (*http.Response, error) {
		return &http.Response{
			StatusCode: http.StatusOK,
			Body:       io.NopCloser(strings.NewReader(`{"response":{"state":"offline"}}`)),
			Header:     make(http.Header),
			Request:    req,
		}, nil
	})
	t.Cleanup(func() { http.DefaultTransport = previous })
	connection := &ownerConnection{
		Connection: inet.NewConnection("123", "test-token", ownerHost, "test"),
		vin:        testVIN,
	}
	defer connection.Close()
	ctx, cancel := context.WithTimeout(context.Background(), 20*time.Millisecond)
	defer cancel()
	if err := wakeOwnerVehicle(ctx, connection, "123"); !errors.Is(err, context.DeadlineExceeded) {
		t.Fatalf("offline vehicle must not be reported ready: %v", err)
	}
}
