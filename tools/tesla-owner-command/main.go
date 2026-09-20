package main

import (
	"bytes"
	"context"
	"crypto/ecdsa"
	"crypto/elliptic"
	"crypto/tls"
	"crypto/x509"
	"encoding/base64"
	"encoding/json"
	"encoding/pem"
	"errors"
	"fmt"
	"io"
	"math"
	"net/http"
	"os"
	"strconv"
	"strings"
	"time"

	"github.com/teslamotors/vehicle-command/pkg/connector/inet"
	"github.com/teslamotors/vehicle-command/pkg/protocol"
	"github.com/teslamotors/vehicle-command/pkg/vehicle"
	"google.golang.org/protobuf/encoding/protojson"
)

const (
	ownerHost      = "owner-api.teslamotors.com"
	maxInputBytes  = 64 * 1024
	commandTimeout = 90 * time.Second
)

type request struct {
	VIN         string          `json:"vin"`
	VehicleID   string          `json:"vehicleID"`
	AccessToken string          `json:"accessToken"`
	PrivateKey  string          `json:"privateKey"`
	Operation   string          `json:"operation"`
	Schedule    json.RawMessage `json:"schedule"`
	ScheduleID  uint64          `json:"scheduleID"`
}

// Owner endpoints require the numeric ID, but the signed protocol requires VIN.
// Embedding also retains the SDK's Owner wake and signed-command transport.
type ownerConnection struct {
	*inet.Connection
	vin string
}

func (c *ownerConnection) VIN() string { return c.vin }

// inet's private http.Client uses http.DefaultTransport. Guard every HTTP hop,
// including redirects and the SDK's automatic HTTP 421 regional rerouting.
type ownerTransport struct {
	transport *http.Transport
}

func (t *ownerTransport) RoundTrip(req *http.Request) (*http.Response, error) {
	if req.URL.Scheme != "https" || req.URL.Host != ownerHost || req.URL.User != nil ||
		(req.Host != "" && req.Host != ownerHost) {
		return nil, errors.New("non-Owner HTTP destination refused")
	}
	return t.transport.RoundTrip(req)
}

func decodeRequest(input io.Reader) (*request, *vehicle.ChargeSchedule, error) {
	raw, err := io.ReadAll(io.LimitReader(input, maxInputBytes+1))
	if err != nil || len(raw) > maxInputBytes {
		return nil, nil, errors.New("request unreadable or exceeds 64 KiB")
	}
	decoder := json.NewDecoder(bytes.NewReader(raw))
	decoder.DisallowUnknownFields()
	var req request
	if err := decoder.Decode(&req); err != nil {
		return nil, nil, errors.New("invalid request JSON")
	}
	if err := decoder.Decode(new(any)); err != io.EOF {
		return nil, nil, errors.New("expected exactly one JSON request")
	}
	if len(req.VIN) != 17 || strings.IndexFunc(req.VIN, func(r rune) bool {
		return !strings.ContainsRune("0123456789ABCDEFGHJKLMNPRSTUVWXYZ", r)
	}) >= 0 {
		return nil, nil, errors.New("invalid VIN")
	}
	id, err := strconv.ParseUint(req.VehicleID, 10, 64)
	if err != nil || id == 0 || strings.IndexFunc(req.VehicleID, func(r rune) bool {
		return r < '0' || r > '9'
	}) >= 0 {
		return nil, nil, errors.New("vehicleID must be a positive numeric string")
	}
	if req.AccessToken == "" || strings.IndexFunc(req.AccessToken, func(r rune) bool {
		return r < 33 || r > 126
	}) >= 0 {
		return nil, nil, errors.New("invalid access token")
	}
	switch req.Operation {
	case "get":
		if len(req.Schedule) != 0 || req.ScheduleID != 0 {
			return nil, nil, errors.New("get does not accept schedule or scheduleID")
		}
	case "remove":
		if len(req.Schedule) != 0 || req.ScheduleID == 0 {
			return nil, nil, errors.New("remove requires only a positive scheduleID")
		}
	case "add":
		if req.ScheduleID != 0 {
			return nil, nil, errors.New("add uses schedule.id, not scheduleID")
		}
		schedule, err := decodeSchedule(req.Schedule)
		if err != nil {
			return nil, nil, err
		}
		return &req, schedule, nil
	default:
		return nil, nil, errors.New("operation must be get, add, or remove")
	}
	return &req, nil, nil
}

func decodeSchedule(raw json.RawMessage) (*vehicle.ChargeSchedule, error) {
	var schedule vehicle.ChargeSchedule
	if err := protojson.Unmarshal(raw, &schedule); err != nil {
		return nil, errors.New("invalid charge schedule JSON")
	}
	// Protobuf defaults are valid for midnight and the equator. Require the
	// corresponding fields rather than silently creating a schedule at zero.
	var fields map[string]json.RawMessage
	if err := json.Unmarshal(raw, &fields); err != nil {
		return nil, errors.New("invalid charge schedule JSON")
	}
	present := func(name string) bool {
		value, ok := fields[name]
		return ok && !bytes.Equal(bytes.TrimSpace(value), []byte("null"))
	}
	if schedule.Id == 0 || !schedule.Enabled || !schedule.OneTime ||
		schedule.DaysOfWeek < 1 || schedule.DaysOfWeek > 127 ||
		(!schedule.StartEnabled && !schedule.EndEnabled) {
		return nil, errors.New("schedule requires positive id, enabled, oneTime, daysOfWeek, and an enabled time")
	}
	if schedule.StartTime < 0 || schedule.StartTime > 1439 ||
		schedule.EndTime < 0 || schedule.EndTime > 1439 ||
		(schedule.StartEnabled && !present("startTime")) ||
		(schedule.EndEnabled && !present("endTime")) {
		return nil, errors.New("enabled schedule times must be supplied in minutes 0..1439")
	}
	latitude, longitude := float64(schedule.Latitude), float64(schedule.Longitude)
	if !present("latitude") || !present("longitude") ||
		math.IsNaN(latitude) || math.IsNaN(longitude) ||
		math.IsInf(latitude, 0) || math.IsInf(longitude, 0) ||
		latitude < -90 || latitude > 90 || longitude < -180 || longitude > 180 {
		return nil, errors.New("schedule requires valid latitude and longitude")
	}
	return &schedule, nil
}

func decodeKey(encoded string) (protocol.ECDHPrivateKey, error) {
	raw, err := base64.StdEncoding.DecodeString(encoded)
	if err != nil {
		return nil, errors.New("invalid base64 private key")
	}
	block, rest := pem.Decode(raw)
	if block == nil || block.Type != "PRIVATE KEY" || len(block.Headers) != 0 || len(bytes.TrimSpace(rest)) != 0 {
		return nil, errors.New("private key must be a single PKCS8 PEM block")
	}
	parsed, err := x509.ParsePKCS8PrivateKey(block.Bytes)
	if err != nil {
		return nil, errors.New("invalid PKCS8 private key")
	}
	key, ok := parsed.(*ecdsa.PrivateKey)
	if !ok || key.Curve != elliptic.P256() {
		return nil, errors.New("private key must use P256")
	}
	return protocol.UnmarshalECDHPrivateKey(key.D.FillBytes(make([]byte, 32))), nil
}

// Never include SDK error text: HTTP errors can contain arbitrary server bodies.
func commandError(stage string, err error) error {
	var httpError *inet.HTTPError
	if errors.As(err, &httpError) {
		return fmt.Errorf("%s failed (HTTP %d)", stage, httpError.Code)
	}
	if errors.Is(err, context.DeadlineExceeded) || errors.Is(err, context.Canceled) {
		return fmt.Errorf("%s timed out", stage)
	}
	return fmt.Errorf("%s failed", stage)
}

func run(ctx context.Context) (any, error) {
	if len(os.Args) != 1 {
		return nil, errors.New("provide the JSON request on stdin; arguments are not accepted")
	}
	req, schedule, err := decodeRequest(os.Stdin)
	if err != nil {
		return nil, err
	}
	key, err := decodeKey(req.PrivateKey)
	if err != nil {
		return nil, err
	}
	transport := http.DefaultTransport.(*http.Transport).Clone()
	transport.Proxy = nil
	transport.TLSClientConfig = &tls.Config{MinVersion: tls.VersionTLS13}
	http.DefaultTransport = &ownerTransport{transport: transport}
	defer transport.CloseIdleConnections()
	connection := &ownerConnection{
		Connection: inet.NewConnection(req.VehicleID, "Bearer "+req.AccessToken, ownerHost, "TWCManager-owner-command/1"),
		vin:        req.VIN,
	}
	car, err := vehicle.NewVehicle(connection, key, nil)
	if err != nil {
		return nil, commandError("vehicle initialization", err)
	}
	if err := car.Connect(ctx); err != nil {
		return nil, commandError("vehicle connection", err)
	}
	defer car.Disconnect()
	if err := wakeOwnerVehicle(ctx, connection, req.VehicleID); err != nil {
		return nil, commandError("Owner wake", err)
	}
	if err := car.StartSession(ctx, nil); err != nil {
		return nil, commandError("signed session", err)
	}
	switch req.Operation {
	case "get":
		state, err := car.GetState(ctx, vehicle.StateCategoryChargeSchedule)
		if err != nil {
			return nil, commandError("schedule read", err)
		}
		if state.GetChargeScheduleState() == nil {
			return nil, errors.New("vehicle returned no charge schedule state")
		}
		raw, err := protojson.Marshal(state)
		if err != nil {
			return nil, errors.New("cannot encode schedule state")
		}
		return json.RawMessage(raw), nil
	case "add":
		if err := car.AddChargeSchedule(ctx, schedule); err != nil {
			return nil, commandError("schedule add", err)
		}
		return struct {
			ID     uint64 `json:"id"`
			Result bool   `json:"result"`
		}{schedule.Id, true}, nil
	case "remove":
		if err := car.RemoveChargeSchedule(ctx, req.ScheduleID); err != nil {
			return nil, commandError("schedule removal", err)
		}
		return map[string]bool{"result": true}, nil
	}
	return nil, errors.New("unsupported operation")
}

func wakeOwnerVehicle(ctx context.Context, connection *ownerConnection, vehicleID string) error {
	for {
		raw, err := connection.SendFleetAPICommand(ctx, "api/1/vehicles/"+vehicleID+"/wake_up", nil)
		if err != nil {
			return err
		}
		var response struct {
			Vehicle struct {
				State string `json:"state"`
			} `json:"response"`
		}
		if err := json.Unmarshal(raw, &response); err != nil || response.Vehicle.State == "" {
			return errors.New("invalid wake response")
		}
		if response.Vehicle.State == "online" {
			return nil
		}
		// SDK v0.4.1 Wakeup returns nil even for a still-offline response.
		// Wait for actual readiness before beginning the signed session.
		select {
		case <-ctx.Done():
			return ctx.Err()
		case <-time.After(2 * time.Second):
		}
	}
}

func main() {
	ctx, cancel := context.WithTimeout(context.Background(), commandTimeout)
	defer cancel()
	type outcome struct {
		value any
		err   error
	}
	completed := make(chan outcome, 1)
	go func() {
		value, err := run(ctx)
		completed <- outcome{value, err}
	}()
	var result outcome
	select {
	case result = <-completed:
	case <-ctx.Done():
		result.err = errors.New("Owner command timed out")
	}
	if result.err != nil {
		result.value = map[string]string{"error": result.err.Error()}
	}
	if err := json.NewEncoder(os.Stdout).Encode(result.value); err != nil || result.err != nil {
		os.Exit(1)
	}
}
