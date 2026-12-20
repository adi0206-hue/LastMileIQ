"""Repository interfaces, exceptions, and concrete SQLite / DynamoDB implementations."""
from repositories.dynamodb_forecasts import DynamoDBForecastRepository
from repositories.dynamodb_notifications import DynamoDBIdempotencyRepository, DynamoDBNotificationRepository
from repositories.dynamodb_orders import DynamoDBOrderRepository
from repositories.interfaces import (
    ConcurrencyConflict,
    ExpiredRescheduleToken,
    ForecastRepositoryInterface,
    IdempotencyConflict,
    IdempotencyRepositoryInterface,
    InvalidRescheduleState,
    InvalidRescheduleToken,
    NotificationRepositoryInterface,
    OrderNotFound,
    OrderRepositoryInterface,
    UserRepositoryInterface,
)
from repositories.sqlite_forecasts import SQLiteForecastRepository
from repositories.sqlite_notifications import SQLiteIdempotencyRepository, SQLiteNotificationRepository
from repositories.sqlite_orders import SQLiteOrderRepository
from repositories.sqlite_users import SQLiteUserRepository

__all__ = [
    "OrderRepositoryInterface",
    "UserRepositoryInterface",
    "ForecastRepositoryInterface",
    "NotificationRepositoryInterface",
    "IdempotencyRepositoryInterface",
    "OrderNotFound",
    "InvalidRescheduleToken",
    "ExpiredRescheduleToken",
    "InvalidRescheduleState",
    "ConcurrencyConflict",
    "IdempotencyConflict",
    "SQLiteOrderRepository",
    "SQLiteUserRepository",
    "SQLiteForecastRepository",
    "SQLiteNotificationRepository",
    "SQLiteIdempotencyRepository",
    "DynamoDBOrderRepository",
    "DynamoDBForecastRepository",
    "DynamoDBNotificationRepository",
    "DynamoDBIdempotencyRepository",
]
