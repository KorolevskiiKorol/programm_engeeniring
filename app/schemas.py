from datetime import datetime, timezone
from enum import StrEnum
from typing import Annotated
from uuid import UUID

from pydantic import AwareDatetime, BaseModel, ConfigDict, EmailStr, Field, StringConstraints, field_validator, model_validator

ID = Annotated[int, Field(gt=0, le=9_223_372_036_854_775_807)]
Name = Annotated[str, StringConstraints(strip_whitespace=True, min_length=2, max_length=160)]
Reason = Annotated[str, StringConstraints(strip_whitespace=True, min_length=3, max_length=600)]
Money = Annotated[int, Field(strict=True, ge=0, le=100_000_000, description="Сумма в копейках")]
Qty = Annotated[int, Field(strict=True, gt=0, le=1000)]
PostalCode = Annotated[str, StringConstraints(pattern=r"^[0-9]{6}$")]
Label = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=100)]


class Input(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


class PasswordInput(Input):
    model_config = ConfigDict(extra="forbid")
    email: EmailStr
    name: Name
    password: str = Field(min_length=10, max_length=128, examples=["MyFlowerPass123!"])


class StaffInput(PasswordInput):
    role: str = Field(pattern=r"^(admin|florist|courier)$", examples=["florist"])


class Profile(BaseModel):
    id: int
    email: EmailStr
    name: str
    role: str


class Token(BaseModel):
    access_token: str
    token_type: str = "bearer"


class Policy(StrEnum):
    none = "none"
    approval = "approval"
    equivalent = "equivalent"


class Status(StrEnum):
    created = "created"
    awaiting_payment = "awaiting_payment"
    paid = "paid"
    confirmed = "confirmed"
    assembling = "assembling"
    ready = "ready"
    in_delivery = "in_delivery"
    delivered = "delivered"
    cancelled = "cancelled"


class Sort(StrEnum):
    newest = "newest"
    price_asc = "price_asc"
    price_desc = "price_desc"
    popularity = "popularity"


class Choice(Input):
    sku_id: ID
    quantity: Qty


class RecipeLine(Choice):
    allow_substitution: bool = True


class CustomRecipe(Input):
    components: list[Choice] = Field(min_length=1, max_length=30)

    @model_validator(mode="after")
    def unique_skus(self):
        if len({component.sku_id for component in self.components}) != len(self.components):
            raise ValueError("Каждый SKU должен встречаться в составе один раз")
        return self


class CartItemInput(Input):
    product_id: ID | None = None
    components: list[Choice] | None = Field(default=None, min_length=1, max_length=30)
    quantity: Qty = 1

    @model_validator(mode="after")
    def one_type(self):
        if (self.product_id is None) == (self.components is None):
            raise ValueError("Укажите товар или состав индивидуального букета")
        if self.components is not None:
            CustomRecipe(components=self.components)
        return self


class CartItemUpdate(Input):
    quantity: Qty
    components: list[Choice] | None = Field(default=None, min_length=1, max_length=30)

    @model_validator(mode="after")
    def valid_recipe(self):
        if self.components is not None:
            CustomRecipe(components=self.components)
        return self


class Contact(Input):
    name: Name
    phone: str = Field(pattern=r"^\+[1-9][0-9]{9,14}$", examples=["+79990001122"])


class Checkout(Input):
    model_config = ConfigDict(json_schema_extra={"example": {
        "buyer": {"name": "Анна Покупатель", "phone": "+79990001122"},
        "buyer_email": "buyer@flowershop.dev",
        "recipient": {"name": "Мария Получатель", "phone": "+79990003344"},
        "postal_code": "190000", "address": "Невский проспект, 10", "slot_id": 1,
        "substitution_policy": "approval", "card_text": "С днём рождения!", "wishes": "Упакуйте в крафт",
        "courier_comment": "Позвоните получателю у подъезда", "anonymous": True, "contact_recipient": True,
    }})
    buyer: Contact
    buyer_email: EmailStr
    recipient: Contact
    postal_code: PostalCode = Field(examples=["190000"])
    address: str = Field(min_length=5, max_length=350, examples=["Невский проспект, 10"])
    slot_id: ID
    substitution_policy: Policy
    card_text: str = Field(default="", max_length=600)
    wishes: str = Field(default="", max_length=1000)
    courier_comment: str = Field(default="", max_length=600)
    anonymous: bool = False
    contact_recipient: bool = True
    expected_total: Annotated[int, Field(strict=True, ge=0, le=9_223_372_036_854_775_807)] | None = None


class CategoryInput(Input):
    name: Name
    active: bool = True


class SkuInput(Input):
    code: str = Field(pattern=r"^[A-Za-z0-9_-]{2,40}$")
    name: Name
    kind: str = Field(pattern=r"^(stem|material|accessory)$")
    color: str = Field(default="", max_length=60)
    unit_price: Money
    custom_allowed: bool = False
    active: bool = True


class ReplacementRule(Input):
    equivalent: bool = False


class ProductInput(Input):
    category_id: ID
    name: Name
    description: str = Field(min_length=3, max_length=4000)
    price: Annotated[Money, Field(gt=0)]
    photos: list[Annotated[str, StringConstraints(pattern=r"^(https?://[^\s]+|/media/[^\s]+)$", max_length=1000)]] = Field(min_length=1, max_length=8)
    keywords: list[Label] = Field(default_factory=list, max_length=30)
    occasions: list[Label] = Field(default_factory=list, max_length=20)
    colors: list[Label] = Field(default_factory=list, max_length=20)
    attributes: dict[Label, str] = Field(default_factory=dict, max_length=30)
    active: bool = True
    components: list[RecipeLine] = Field(min_length=1, max_length=30)

    @model_validator(mode="after")
    def unique_skus(self):
        if len({line.sku_id for line in self.components}) != len(self.components):
            raise ValueError("Каждый SKU должен встречаться в рецепте один раз")
        return self


class ActiveInput(Input):
    active: bool


class BatchInput(Input):
    sku_id: ID
    lot: Name
    quantity: Annotated[int, Field(strict=True, ge=0, le=1_000_000)]
    expires_at: AwareDatetime | None = None
    reason: Reason


class Adjustment(Input):
    quantity: Annotated[int, Field(strict=True, ge=0, le=1_000_000)]
    reason: Reason


class ZoneInput(Input):
    name: Name
    postal_prefixes: list[Annotated[str, StringConstraints(pattern=r"^[0-9]{1,6}$")]] = Field(min_length=1, max_length=100)
    tariff: Money
    active: bool = True


class SlotInput(Input):
    zone_id: ID
    starts_at: AwareDatetime
    ends_at: AwareDatetime
    capacity: Annotated[int, Field(gt=0, le=10000)]
    surcharge: Money = 0
    active: bool = True

    @model_validator(mode="after")
    def valid_interval(self):
        if self.ends_at <= self.starts_at:
            raise ValueError("Окончание интервала должно быть позже начала")
        return self


class HolidayInput(Input):
    disabled_products: list[ID] = Field(default_factory=list, max_length=200)
    substitution_policies: set[Policy] = Field(default_factory=lambda: set(Policy), min_length=1)
    capacity_limit: Annotated[int, Field(ge=0, le=10000)] | None = None
    cutoff_at: AwareDatetime | None = None


class SettingsInput(Input):
    reserve_minutes: int = Field(ge=1, le=1440)
    preorder_days: int = Field(ge=1, le=365)
    assembly_minutes: int = Field(ge=0, le=1440)
    custom_min_stems: int = Field(ge=1, le=1000)
    custom_max_stems: int = Field(ge=1, le=1000)
    custom_fee: Money

    @model_validator(mode="after")
    def valid_range(self):
        if self.custom_min_stems > self.custom_max_stems:
            raise ValueError("Минимум стеблей превышает максимум")
        return self


class ReplaceInput(Input):
    item_id: ID
    original_id: ID
    replacement_id: ID
    quantity: Qty
    reason: Reason


class Decision(Input):
    accept: bool


class Note(Input):
    reason: Reason


class DeliveryChange(Note):
    expected_version: ID | None = None
    slot_id: ID
    postal_code: PostalCode
    address: str = Field(min_length=5, max_length=350)


class Handoff(Input):
    courier_id: ID | None = None


class TimedEvent(Input):
    occurred_at: AwareDatetime

    @field_validator("occurred_at")
    @classmethod
    def to_utc(cls, value):
        return value.astimezone(timezone.utc)


class CourierEvent(TimedEvent):
    event_id: Label
    status: str = Field(pattern=r"^(delivered|failed)$")
    comment: str = Field(default="", max_length=600)


class DeliveryEvent(CourierEvent):
    external_id: Label


class PaymentEvent(TimedEvent):
    event_id: Label
    external_id: Label
    status: str = Field(pattern=r"^(succeeded|failed|refunded)$")
    amount: Annotated[int, Field(strict=True, ge=0)]
    currency: str = Field(default="RUB", pattern=r"^RUB$")


class DemoPayment(Input):
    status: str = Field(default="succeeded", pattern=r"^(succeeded|failed|refunded)$")
    event_id: Label | None = None


class ReviewInput(Input):
    rating: int = Field(ge=1, le=5)
    text: str = Field(min_length=3, max_length=3000)


class Visibility(Input):
    visible: bool


class OrderCreated(BaseModel):
    id: UUID
    status: Status
    subtotal: int
    delivery_fee: int
    total: int
    currency: str = "RUB"
    reserve_until: datetime
    version: int


class PaymentView(BaseModel):
    order_id: UUID
    external_id: str
    payment_url: str
    amount: int
    currency: str
    status: str
    updated_at: datetime


class DeliverySlot(BaseModel):
    id: int
    zone_id: int
    starts_at: datetime
    ends_at: datetime
    ready_by: datetime
    delivery_fee: int
    remaining: int
