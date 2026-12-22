"""Models used by the funcache tests."""
from django.db import models


class MyModel(models.Model):
    name = models.CharField(max_length=50, blank=True)

    def __str__(self):
        return self.name


class MyModelProxy(MyModel):
    class Meta:
        proxy = True


class ChildModel(MyModel):
    """Multi-table inheritance: saving a child also writes the MyModel row."""

    extra = models.CharField(max_length=50, blank=True)


class RelatedModel(models.Model):
    parent = models.ForeignKey(MyModel, on_delete=models.CASCADE)
